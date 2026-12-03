import fs from 'node:fs';
import assert from 'node:assert/strict';
import path from 'node:path';
import { spawnSync } from 'node:child_process';

const ROOT = process.env.REAL_E2E_ROOT;
const WT = process.env.CINDY_WORKTREE;
const HOST = process.env.HOST_ORIGIN;
const PROFILE = process.env.PROFILE_DIR;
const ROOM = process.env.ROOM_ID;
const EMAIL = process.env.ACCOUNT_EMAIL;
const MAIL = process.env.MAIL_FILE;
const CHROME = process.env.CHROME_BIN;
const PYTHON = process.env.PYTHON;
const BIN = process.env.PARTNER_LAUNCHER;
const CHAT = process.env.CHAT_BASE;
const TOKEN = process.env.ACCOUNT_TOKEN;
const PARTNER = process.env.PARTNER_ID;
const EVIDENCE = path.join(ROOT, 's03-evidence');
const PLAN = '[data-testid=bot-group-plan]';
fs.mkdirSync(EVIDENCE, { recursive: true });
const { chromium } = await import('file://' + path.join(WT, 'node_modules/playwright-core/index.mjs'));
let browser = await chromium.launch({ executablePath: CHROME, headless: true,
  args: ['--no-sandbox', '--disable-dev-shm-usage'] });
const shot = (page, name) => page.screenshot({ path: path.join(EVIDENCE, name + '.png'), fullPage: true });
const lastEmailRequest = new Map();
function lastCodeAfter(offset) {
  try {
    const text = fs.readFileSync(MAIL, 'utf8').slice(offset);
    return [...text.matchAll(/(\d{6})/g)].at(-1)?.[1] ?? null;
  } catch { return null; }
}
async function pairAndLogin(page, email) {
  const pair = spawnSync(PYTHON, [BIN, 'pair', '--profile', PROFILE, '--json'],
    { encoding:'utf8', env:process.env, timeout:15000 });
  assert.equal(pair.status,0,'pair link required');
  await page.goto(JSON.parse(pair.stdout).pairUrl, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('[data-testid=login-panel-entry], [data-testid=login-panel-identifier]', { timeout: 180000 });
  if (await page.locator('[data-testid=login-panel-entry]').count()) await page.click('[data-testid=login-entry-continue]');
  await page.waitForSelector('[data-testid=login-panel-identifier]', { timeout: 60000 });
  const cooldown = (lastEmailRequest.get(email) || 0) + 62000 - Date.now();
  if (cooldown > 0) await new Promise(resolve => setTimeout(resolve, cooldown));
  const offset = fs.existsSync(MAIL) ? fs.statSync(MAIL).size : 0;
  await page.fill('[data-testid=login-panel-identifier] input[type=email]', email);
  await page.click('[data-testid=login-continue-button]');
  lastEmailRequest.set(email, Date.now());
  for (let i = 0; i < 20; i += 1) {
    const agree = page.locator('button').filter({ hasText: /^\s*(同意|Agree|Accept)\s*$/ }).first();
    if (await agree.count() && await agree.isVisible()) { await agree.click(); break; }
    if (await page.locator('[data-testid=login-panel-verification]').count()) break;
    await new Promise((r) => setTimeout(r, 300));
  }
  await page.waitForSelector('[data-testid=login-panel-verification]', { timeout: 40000 });
  let code = null;
  for (let i = 0; i < 300 && !code; i += 1) { code = lastCodeAfter(offset); if (!code) await new Promise((r) => setTimeout(r, 100)); }
  if (!code) throw new Error('email code not delivered');
  await page.fill('[data-testid=login-panel-verification] input', code);
  await page.click('[data-testid=login-panel-verification] button[type=submit]');
  let user = null;
  for (let i = 0; i < 180 && !user; i += 1) {
    try { user = await page.evaluate(() => { const u = window.__cindyBoot?.auth?.user; return u ? (u.displayName ?? u.name ?? u.id) : null; }); } catch {}
    if (!user) await new Promise((r) => setTimeout(r, 500));
  }
  if (!user) throw new Error('login did not reach the renderer');
  await page.waitForLoadState('domcontentloaded').catch(() => {});
  await new Promise((r) => setTimeout(r, 2000));
  return user;
}
async function dismissAnnouncement(page) {
  for (const text of ['我知道了', 'Got it']) {
    const button = page.locator('button').filter({ hasText: text }).first();
    if (await button.count() && await button.isVisible()) { await button.click().catch(() => {}); break; }
  }
  await page.keyboard.press('Escape').catch(() => {});
}
async function rpc(page, action, args = []) {
  return page.evaluate(async ({action,args}) => {
    const response = await fetch('/selfhost-web/rpc',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action,args})});
    return {status:response.status,value:await response.json()};
  }, {action,args});
}
async function chat(method, route, body) {
  const response = await fetch(CHAT + '/v1' + route, {
    method, headers: {Authorization: 'Bearer ' + TOKEN, 'Content-Type': 'application/json', 'X-Chat-Actor': PARTNER},
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const value = await response.json();
  if (!response.ok) throw new Error('chat ' + response.status + ' ' + JSON.stringify(value));
  return value;
}
async function executions() { return chat('GET', '/conversations/' + ROOM + '/executions'); }
async function waitExecution(predicate, label, timeout = 60000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    const found = (await executions()).find(predicate);
    if (found) return found;
    await new Promise(r => setTimeout(r, 200));
  }
  throw new Error('timed out waiting for ' + label);
}
async function planRow(planId) {
  const result = await rpc(page, 'group', [ROOM]);
  assert.equal(result.status, 200, JSON.stringify(result.value));
  return result.value.group.plans.find((plan) => plan.id === planId) || null;
}
async function waitPlan(planId, predicate, label, timeout = 90000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    const row = await planRow(planId);
    if (row && predicate(row)) return row;
    await new Promise(r => setTimeout(r, 250));
  }
  throw new Error('timed out waiting for plan ' + label);
}
async function claim(row, label) {
  if (row.status !== 'queued') return row;
  return (await chat('POST', '/executions/claim', {operationId: crypto.randomUUID(), executorId: 's03-ui', executionId: row.id})).execution;
}
async function createPlan(label, task) {
  const sent = await rpc(page, 'send', [{groupId: ROOM, clientId: crypto.randomUUID(),
    text: label + ' request', mentions: {botIds: [PARTNER]}, division: true}]);
  assert.equal(sent.status, 200, JSON.stringify(sent));
  const created = await rpc(page, 'planCreate', [{groupId: ROOM, sourceMessageId: sent.value.messageId,
    organizerId: PARTNER, request: label + ' plan', steps: [{botId: PARTNER, task}]}]);
  assert.equal(created.status, 200, JSON.stringify(created));
  const planId = created.value.plan.id;
  const started = await rpc(page, 'planAction', [{groupId: ROOM, planId, action: 'start'}]);
  assert.equal(started.status, 200, JSON.stringify(started));
  const queued = await waitExecution(row => row.plan_id === planId && ['queued', 'running'].includes(row.status),
    label + ' claim');
  return { planId, execution: await claim(queued, label) };
}
async function complete(execution, text) {
  const row = await waitExecution(item => item.id === execution.id && item.status === 'running', 'running execution');
  await chat('POST', '/conversations/' + ROOM + '/executions/' + row.id, {
    operationId: crypto.randomUUID(), executorId: 's03-ui', epoch: row.epoch, action: 'complete',
    content: [{type: 'text', text}], mentions: []});
  return waitExecution(item => item.id === row.id && ['completed', 'succeeded', 'cancelled', 'failed'].includes(item.status),
    'completed execution');
}
async function heartbeat(execution, acknowledged) {
  return chat('POST', '/conversations/' + ROOM + '/executions/' + execution.id, {
    operationId: crypto.randomUUID(), executorId: 's03-ui', epoch: execution.epoch,
    action: 'heartbeat', capabilities: ['pause', 'interject'],
    ...(acknowledged ? {acknowledged} : {})});
}
const panel = (planId) => `${PLAN}[data-plan-id="${planId}"] [data-selfhost-runtime-control]`;
const action = (planId, name) => `${PLAN}[data-plan-id="${planId}"] [data-runtime-action="${name}"]`;
async function panelText(planId) { return (await page.locator(panel(planId)).textContent())?.trim() ?? ''; }
async function cardState(planId) {
  return page.evaluate((planId) => {
    const card = document.querySelector(`[data-testid=bot-group-plan][data-plan-id="${planId}"]`);
    const panel = card?.querySelector('[data-selfhost-runtime-control]');
    const states = {};
    for (const node of panel?.querySelectorAll('[data-runtime-action]') || []) {
      states[node.dataset.runtimeAction] = node.hidden ? 'hidden' : 'shown';
    }
    const input = panel?.querySelector('[data-runtime-interject]');
    return {header: card?.getAttribute('data-plan-status') || null,
      label: panel?.querySelector('[data-runtime-status]')?.textContent || null,
      buttons: states, input: input ? (input.hidden ? 'hidden' : 'shown') : null};
  }, planId);
}
async function waitPanel(planId, text, label, timeout = 90000) {
  await page.waitForFunction(({planId, text}) => {
    const node = document.querySelector(`[data-testid=bot-group-plan][data-plan-id="${planId}"] [data-selfhost-runtime-control]`);
    return node?.textContent.includes(text);
  }, {planId, text}, {timeout}).catch(() => { throw new Error('timed out waiting for ' + label + ': ' + planId); });
}
async function waitPanelNot(planId, text, label, timeout = 90000) {
  await page.waitForFunction(({planId, text}) => {
    const node = document.querySelector(`[data-testid=bot-group-plan][data-plan-id="${planId}"] [data-selfhost-runtime-control]`);
    return node && !node.textContent.includes(text);
  }, {planId, text}, {timeout}).catch(() => { throw new Error('timed out waiting for ' + label + ': ' + planId); });
}
async function buttons(planId) {
  return page.evaluate((planId) => {
    const card = document.querySelector(`[data-testid=bot-group-plan][data-plan-id="${planId}"]`);
    const states = {};
    for (const node of card?.querySelectorAll('[data-runtime-action]') || []) {
      states[node.dataset.runtimeAction] = node.hidden ? 'hidden' : 'shown';
    }
    return states;
  }, planId);
}
async function restartHost() {
  const stop = spawnSync(PYTHON, [BIN, 'stop', '--profile', PROFILE, '--json'],
    {encoding: 'utf8', env: process.env, timeout: 120000});
  const start = spawnSync(PYTHON, [BIN, 'start', '--profile', PROFILE, '--repo', WT,
    '--backend-repo', WT, '--room-name', 'S03 Project Room', '--json'],
    {encoding: 'utf8', env: process.env, timeout: 900000});
  fs.writeFileSync(path.join(EVIDENCE, 'restart.json'), JSON.stringify({
    stop: {status: stop.status, signal: stop.signal, stdout: stop.stdout, stderr: stop.stderr},
    start: {status: start.status, signal: start.signal, stdout: start.stdout, stderr: start.stderr},
  }, null, 2));
  if (start.status !== 0) throw new Error('host restart failed: ' + start.stderr + start.stdout);
  return JSON.parse(start.stdout);
}
let page = null;
try {
  const context = await browser.newContext({ viewport: { width: 1280, height: 860 } });
  page = await context.newPage();
  const user = await pairAndLogin(page, EMAIL);
  assert.equal(user, 'QA Owner');
  const a = await createPlan('A', 'A completed task');
  await complete(a.execution, 'CONTROLLED_A_DONE');
  await waitPlan(a.planId, plan => plan.status === 'done', 'A done');
  const b = await createPlan('B', 'B running task');
  await page.goto(HOST + '/#/bots/groups/' + ROOM, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector(`${PLAN}[data-plan-id="${a.planId}"]`, { timeout: 90000 });
  await page.waitForSelector(`${PLAN}[data-plan-id="${b.planId}"]`, { timeout: 90000 });
  await page.waitForSelector(panel(a.planId), { timeout: 60000 });
  await page.waitForSelector(panel(b.planId), { timeout: 60000 });
  await dismissAnnouncement(page);
  await waitPanel(a.planId, 'completed', 'A completed card');
  await waitPanel(b.planId, 'running', 'B running card');
  const cards = await page.evaluate(() => [...document.querySelectorAll('[data-testid=bot-group-plan]')]
    .map(node => ({planId: node.getAttribute('data-plan-id'), panel: node.querySelector('[data-selfhost-runtime-control]')?.getAttribute('data-selfhost-runtime-control')})));
  assert.equal(cards.length, 2, JSON.stringify(cards));
  assert.equal(cards.find(card => card.planId === a.planId)?.panel, a.planId);
  assert.equal(cards.find(card => card.planId === b.planId)?.panel, b.planId);
  assert.equal(await buttons(b.planId).then(s => s.pause), 'shown');
  assert.equal(await buttons(a.planId).then(s => s.pause), 'hidden');
  assert.equal(await buttons(a.planId).then(s => s.reopen), 'shown');
  await shot(page, '01-two-cards');

  await page.click(action(b.planId, 'pause'));
  await waitPanel(b.planId, '(paused)', 'B paused');
  assert.match(await panelText(b.planId), /running \(paused\)/);
  assert.deepEqual(await buttons(b.planId), {pause: 'hidden', resume: 'shown', stop: 'shown', interject: 'shown', reopen: 'hidden'});
  assert.match(await panelText(a.planId), /completed/);
  const pausedState = await cardState(b.planId);
  assert.equal(pausedState.header, 'running');
  assert.match(pausedState.label, /^running \(paused\)/);
  assert.equal(pausedState.input, 'shown');
  await shot(page, '02-paused-b');

  for (let i = 0; i < 7; i += 1) {
    await page.fill(`${PLAN}[data-plan-id="${b.planId}"] [data-runtime-interject]`, 'seven notes interjection ' + i);
    await page.click(action(b.planId, 'interject'));
  }
  await waitPlan(b.planId, plan => (plan.noteMessageIds || []).length >= 7, 'seven plan notes');
  const execB = await waitExecution(row => row.id === b.execution.id, 'B execution');
  const first = await heartbeat(execB);
  const firstIds = (first.interjections || []).map(note => note.id);
  assert.equal(firstIds.length, 5, 'first interjection batch');
  await heartbeat(execB, firstIds);
  const second = await heartbeat(execB);
  const secondIds = (second.interjections || []).map(note => note.id);
  assert.equal(secondIds.length, 2, 'second interjection batch');
  await heartbeat(execB, secondIds);
  const third = await heartbeat(execB);
  assert.equal((third.interjections || []).length, 0, 'confirmed interjections are not redelivered');
  const noteIds = [...firstIds, ...secondIds];
  assert.equal(new Set(noteIds).size, 7);
  assert.deepEqual([...new Set(noteIds)].sort(), (await planRow(b.planId)).noteMessageIds.slice(-7).sort());

  await page.click(action(b.planId, 'resume'));
  await waitPanelNot(b.planId, '(paused)', 'B resumed');
  assert.match(await panelText(b.planId), /running/);
  assert.deepEqual(await buttons(b.planId), {pause: 'shown', resume: 'hidden', stop: 'shown', interject: 'shown', reopen: 'hidden'});
  await waitExecution(row => row.id === b.execution.id && row.status === 'running' && !row.paused, 'B resumed execution');
  await complete(execB, 'CONTROLLED_B_INTERJECTION_SEEN');
  await waitPanel(b.planId, 'completed', 'B completed');
  await waitPlan(b.planId, plan => plan.status === 'done', 'B done');
  assert.match(await panelText(a.planId), /completed/);
  await shot(page, '03-two-completed');

  const c = await createPlan('C', 'C stop task');
  await page.waitForSelector(`${PLAN}[data-plan-id="${c.planId}"]`, { timeout: 90000 });
  await page.waitForSelector(panel(c.planId), { timeout: 60000 });
  await waitPanel(c.planId, 'running', 'C running');
  await page.click(action(c.planId, 'pause'));
  await waitPanel(c.planId, '(paused)', 'C paused');
  await page.click(action(c.planId, 'stop'));
  const stopping = await waitExecution(row => row.id === c.execution.id && row.status === 'stopping', 'C stopping');
  await chat('POST', '/conversations/' + ROOM + '/executions/' + stopping.id, {
    operationId: crypto.randomUUID(), executorId: 's03-ui', epoch: stopping.epoch, action: 'cancel'});
  await waitPanel(c.planId, 'cancelled', 'C cancelled');
  const stopped = await waitExecution(row => row.id === c.execution.id && row.status === 'cancelled', 'C cancelled execution');
  assert.equal(stopped.status, 'cancelled');
  await page.waitForFunction((planId) =>
    document.querySelector(`[data-testid=bot-group-plan][data-plan-id="${planId}"] [data-testid=bot-group-plan-step]`)
      ?.textContent.includes('已取消'), c.planId, {timeout: 60000});
  const nativeStopped = await page.evaluate((planId) => {
    const card = document.querySelector(`[data-testid=bot-group-plan][data-plan-id="${planId}"]`);
    return card?.querySelector('[data-testid=bot-group-plan-step]')?.textContent || '';
  }, c.planId);
  assert.match(nativeStopped, /已取消/);
  assert.doesNotMatch(nativeStopped, /正在做/);
  assert.match(await panelText(a.planId), /completed/);
  assert.match(await panelText(b.planId), /completed/);
  assert.equal(await buttons(c.planId).then(s => s.reopen), 'shown');
  await shot(page, '04-stopped-c');

  await page.click(action(c.planId, 'reopen'));
  const reopened = await waitExecution(row => row.plan_id && row.plan_id !== c.planId && ['queued', 'running'].includes(row.status),
    'reopened new plan', 90000);
  const reopenedExecution = await claim(reopened, 'reopened');
  await page.waitForSelector(`${PLAN}[data-plan-id="${reopened.plan_id}"]`, { timeout: 90000 });
  await waitPanel(reopened.plan_id, 'running', 'reopened card');
  assert.match(await panelText(c.planId), /cancelled/);
  assert.match(await panelText(a.planId), /completed/);
  await shot(page, '05-reopened-d');

  await page.reload({ waitUntil: 'domcontentloaded' });
  await dismissAnnouncement(page);
  await page.waitForSelector(`${PLAN}[data-plan-id="${c.planId}"]`, { timeout: 90000 });
  await waitPanel(c.planId, 'cancelled', 'C cancelled after reload');
  await waitPanel(reopened.plan_id, 'running', 'reopened running after reload');
  await shot(page, '06-after-reload');

  const restarted = await restartHost();
  const origin = restarted.urls.root.replace(/\/$/, '');
  // A real browser restart against the restarted Host: fresh cookies, normal pairing login.
  await browser.close();
  browser = await chromium.launch({ executablePath: CHROME, headless: true,
    args: ['--no-sandbox', '--disable-dev-shm-usage'] });
  const restartedContext = await browser.newContext({ viewport: { width: 1280, height: 860 } });
  page = await restartedContext.newPage();
  await pairAndLogin(page, EMAIL);
  await page.goto(origin + '/#/bots/groups/' + ROOM, { waitUntil: 'domcontentloaded' });
  await dismissAnnouncement(page);
  await page.waitForSelector(`${PLAN}[data-plan-id="${c.planId}"]`, { timeout: 120000 });
  await page.waitForSelector(panel(reopened.plan_id), { timeout: 120000 });
  await waitPanel(c.planId, 'cancelled', 'C cancelled after restart');
  const afterRestartPlan = await planRow(reopened.plan_id);
  assert.ok(afterRestartPlan, 'reopened plan survives restart');
  const afterStep = afterRestartPlan.steps.find(step => step.position === afterRestartPlan.currentStep);
  const afterStatus = afterStep?.executionStatus || (afterRestartPlan.status === 'done' ? 'completed' : afterRestartPlan.status);
  await waitPanel(reopened.plan_id, afterStatus, 'reopened actual state after restart');
  const restartState = {c: await cardState(c.planId), reopened: await cardState(reopened.plan_id),
    actual: {planStatus: afterRestartPlan.status, executionStatus: afterStep?.executionStatus || null}};
  assert.equal(restartState.c.label.match(/cancelled/) !== null, true);
  assert.equal(restartState.reopened.label.includes(afterStatus), true);
  await shot(page, '07-after-restart');

  fs.writeFileSync(path.join(EVIDENCE, 's03.json'), JSON.stringify({
    ok: true, candidate: process.env.CANDIDATE_SHA || null, user, plans: {a: a.planId, b: b.planId, c: c.planId, reopened: reopened.plan_id},
    executions: {a: a.execution.id, b: b.execution.id, c: c.execution.id, reopened: reopenedExecution.id},
    restart: {entry: restarted, state: restartState},
    cards, interjections: {first: firstIds.length, second: secondIds.length, total: noteIds.length,
      ids: noteIds},
    states: {
      a: await cardState(a.planId), b: await cardState(b.planId), paused: pausedState,
      c: await cardState(c.planId), reopened: await cardState(reopened.plan_id),
    },
    panels: {a: await panelText(a.planId), b: await panelText(b.planId), c: await panelText(c.planId),
      reopened: await panelText(reopened.plan_id)},
    nativeStopped,
    controlledExecutor: 'synthetic HTTP executor; real DeepSeek baseline run-2jcd4mdf',
  }, null, 2));
  process.stdout.write(JSON.stringify({ok: true, cards: cards.length, notes: noteIds.length,
    panels: {paused: await panelText(b.planId), stopped: await panelText(c.planId)}}) + '\n');
} catch (error) {
  fs.writeFileSync(path.join(EVIDENCE, 's03.json'), JSON.stringify({ok: false, error: String(error)}, null, 2));
  process.stdout.write(JSON.stringify({ok: false, error: String(error)}) + '\n');
  process.exitCode = 1;
} finally {
  await browser.close();
}
