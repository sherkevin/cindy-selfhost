import fs from 'node:fs';
import assert from 'node:assert/strict';
import path from 'node:path';
import { spawnSync } from 'node:child_process';

const ROOT = process.env.REAL_E2E_ROOT;
const WT = process.env.CINDY_WORKTREE;
const HOST = process.env.HOST_ORIGIN;
const PROFILE = process.env.PROFILE_DIR;
const ROOM = process.env.ROOM_ID;
const OWNER_EMAIL = process.env.OWNER_EMAIL;
const MEMBER_EMAIL = process.env.MEMBER_EMAIL;
const MAIL = process.env.MAIL_FILE;
const CHROME = process.env.CHROME_BIN;
const PYTHON = process.env.PYTHON;
const BIN = process.env.PARTNER_LAUNCHER;
const CHAT = process.env.CHAT_BASE;
const OWNER_TOKEN = process.env.ACCOUNT_TOKEN;
const SECOND_TOKEN = process.env.SECOND_TOKEN;
const SECOND_ACTOR = process.env.SECOND_ACTOR;
const PARTNER = process.env.PARTNER_ID;
const PARTNER_TOKEN = process.env.PARTNER_TOKEN;
const EXEC = 'd02-ui';
const EVIDENCE = path.join(ROOT, 'd02-evidence');
fs.mkdirSync(EVIDENCE, { recursive: true });
const { chromium } = await import('file://' + path.join(WT, 'node_modules/playwright-core/index.mjs'));
let browser = await chromium.launch({ executablePath: CHROME, headless: true,
  args: ['--no-sandbox', '--disable-dev-shm-usage'] });
const shot = (page, name) => page.screenshot({ path: path.join(EVIDENCE, name + '.png'), fullPage: true });
const screenshots = [];
async function snap(page, name) { await shot(page, name); screenshots.push(name + '.png'); }
const lastEmailRequest = new Map();
function lastCodeAfter(offset) {
  try {
    const text = fs.readFileSync(MAIL, 'utf8').slice(offset);
    return [...text.matchAll(/(\d{6})/g)].at(-1)?.[1] ?? null;
  } catch { return null; }
}
async function pairAndLogin(page, email) {
  const pair = spawnSync(PYTHON, [BIN, 'pair', '--profile', PROFILE, '--json'],
    { encoding: 'utf8', env: process.env, timeout: 15000 });
  assert.equal(pair.status, 0, 'pair link required');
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
  await new Promise((r) => setTimeout(r, 1500));
  await dismissAnnouncement(page);
  return user;
}
async function dismissAnnouncement(page) {
  // The update notice opens a moment after the shell boots; wait for it instead of
  // racing it, or it stays over the group and the timeline never becomes visible.
  for (let i = 0; i < 24; i += 1) {
    const button = page.locator('button').filter({ hasText: /^\s*(我知道了|Got it)\s*$/ }).first();
    if (await button.count().catch(() => 0) && await button.isVisible().catch(() => false)) {
      await button.click({ timeout: 5000 }).catch(() => {});
      await page.waitForTimeout(400);
      continue;
    }
    if (i >= 6) return;
    await page.waitForTimeout(400);
  }
}
async function http(method, url, body, token, extra = {}) {
  const response = await fetch(url, {
    method,
    headers: { Authorization: 'Bearer ' + token, ...(body === undefined ? {} : { 'Content-Type': 'application/json' }), ...extra },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let value = {};
  try { value = await response.json(); } catch { value = {}; }
  return { status: response.status, value };
}
const chat = (method, route, body, token = OWNER_TOKEN) => http(method, CHAT + '/v1' + route, body, token);
const runner = (method, route, body) => http(method, CHAT + '/selfhost/v1/runner' + route, body, PARTNER_TOKEN);
async function requireOk(call, label) {
  assert.equal(call.status, 200, label + ': ' + call.status + ' ' + JSON.stringify(call.value));
  return call.value;
}
async function executions() {
  return requireOk(await chat('GET', '/conversations/' + ROOM + '/executions'), 'executions');
}
async function waitExecution(predicate, label, timeout = 60000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    const found = (await executions()).find(predicate);
    if (found) return found;
    await new Promise(r => setTimeout(r, 200));
  }
  throw new Error('timed out waiting for ' + label);
}
async function mention(text) {
  return requireOk(await chat('POST', '/conversations/' + ROOM + '/messages', {
    operationId: crypto.randomUUID(),
    content: [{ type: 'text', text }],
    mentions: [PARTNER],
  }, SECOND_TOKEN), 'mention');
}
async function claim(label) {
  const deadline = Date.now() + 60000;
  while (Date.now() < deadline) {
    const call = await runner('POST', '/claim', { operationId: crypto.randomUUID(), executorId: EXEC });
    if (call.status === 200 && call.value.execution) return call.value.execution;
    if (call.status !== 200) throw new Error('claim ' + label + ': ' + call.status + ' ' + JSON.stringify(call.value));
    await new Promise(r => setTimeout(r, 200));
  }
  throw new Error('no execution for ' + label);
}
async function file(execution, tool = 'list_files', args = {}) {
  return runner('POST', '/executions/' + execution.id + '/files', {
    executorId: EXEC, epoch: execution.epoch, operationId: crypto.randomUUID(),
    tool, arguments: args,
  });
}
async function complete(execution, text) {
  return runner('POST', '/executions/' + execution.id, {
    executorId: EXEC, epoch: execution.epoch, operationId: crypto.randomUUID(),
    action: 'complete', content: [{ type: 'text', text }], mentions: [],
  });
}
async function accessOf() {
  const rows = await requireOk(await chat('GET', '/conversations/' + ROOM + '/members'), 'members');
  return rows.find(row => (row.actorId ?? row.id) === PARTNER)?.guestAccess;
}
async function waitAccess(value, timeout = 60000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    if (await accessOf() === value) return value;
    await new Promise(r => setTimeout(r, 250));
  }
  throw new Error('access did not become ' + value);
}
const groupUrl = HOST + '/#/bots/groups/' + ROOM;
const settingsUrl = groupUrl + '?groupSettings=1&groupSettingsPage=companion:' + PARTNER;
function watch(page, name) {
  page.on('pageerror', error => process.stderr.write(name + ' pageerror: ' + String(error) + '\n'));
  page.on('console', message => {
    if (message.type() === 'error') process.stderr.write(name + ' console: ' + message.text() + '\n');
  });
}
async function openGroup(page) {
  watch(page, 'group');
  for (let attempt = 0; attempt < 4; attempt += 1) {
    await page.goto(groupUrl, { waitUntil: 'domcontentloaded' });
    if (attempt === 2) await page.reload({ waitUntil: 'domcontentloaded' });
    await page.waitForTimeout(1200);
    await dismissAnnouncement(page);
    // The update notice can open after the shell boots and leave the draft route mounted.
    if (attempt > 0) {
      const entry = page.locator('[data-plugin-ui-element="sidebar"]')
        .getByText('D02 Project Room', { exact: true }).first();
      if (await entry.count() && await entry.isVisible().catch(() => false)) {
        await entry.click({ timeout: 10000 }).catch(() => {});
      }
    }
    // The group timeline, not the composer placeholder, is the stable readiness signal:
    // the placeholder lives in an attribute, and a member without a personal agent still
    // reads the group but may not get a composer.
    const ready = await page.waitForFunction(() => document.body.innerText.includes('D02 Project Room')
      && Boolean(document.querySelector('[data-testid=bot-group-content-header]'))
      && Boolean(document.querySelector('[data-testid=bot-group-timeline]')), null, { timeout: 20000 })
      .then(() => true).catch(() => false);
    if (ready) {
      await page.waitForTimeout(1500);
      return;
    }
    const probe = await page.evaluate(() => ({
      size: document.body.innerText.length,
      header: Boolean(document.querySelector('[data-testid=bot-group-content-header]')),
      timeline: Boolean(document.querySelector('[data-testid=bot-group-timeline]')),
    }));
    process.stderr.write('group attempt ' + attempt + ' at ' + page.url()
      + ' ' + JSON.stringify(probe) + '\n');
    await page.waitForTimeout(2000);
  }
  throw new Error('group UI did not open; still at ' + page.url());
}
async function setAccess(page, label, value) {
  await page.goto(settingsUrl, { waitUntil: 'domcontentloaded' });
  await dismissAnnouncement(page);
  const radio = page.locator('[role=radio]').filter({ hasText: label }).first();
  await radio.waitFor({ timeout: 90000 });
  await radio.click();
  if (label === '可以用工具和资料') {
    const confirm = page.locator('button').filter({ hasText: /^(继续|确认|授权)$/ }).first();
    await confirm.waitFor({ timeout: 15000 });
    await confirm.click();
  }
  await waitAccess(value);
  return value;
}
let page = null;
let memberPage = null;
try {
  const ownerContext = await browser.newContext({ viewport: { width: 1280, height: 860 } });
  page = await ownerContext.newPage();
  const owner = await pairAndLogin(page, OWNER_EMAIL);
  assert.equal(owner, 'D02 Owner');
  const memberContext = await browser.newContext({ viewport: { width: 1280, height: 860 } });
  memberPage = await memberContext.newPage();
  const member = await pairAndLogin(memberPage, MEMBER_EMAIL);
  assert.equal(member, 'Synthetic Member');
  await openGroup(page);
  await openGroup(memberPage);
  await snap(page, '01-owner-group');
  await snap(memberPage, '02-member-group');
  assert.equal(await accessOf(), 'chat');

  // Deny tools while chat stays allowed: the real tool route refuses and the group sees why.
  await mention('D02 deny probe: read index.html');
  const deniedExecution = await claim('deny probe');
  const denied = await file(deniedExecution);
  assert.equal(denied.status, 403, JSON.stringify(denied.value));
  assert.equal(denied.value.error?.code, 'GROUP_AUTHORIZATION_REQUIRED');
  await page.getByText(/工具调用未执行/).first().waitFor({ timeout: 60000 });
  await memberPage.getByText(/工具调用未执行/).first().waitFor({ timeout: 60000 });
  await snap(page, '03-owner-authorization-required');
  await snap(memberPage, '04-member-authorization-required');

  // Allow in the original settings UI; the same running attempt may then use tools.
  await setAccess(page, '可以用工具和资料', 'tools');
  await snap(page, '05-owner-settings-tools');
  const allowed = await file(deniedExecution);
  assert.equal(allowed.status, 200, JSON.stringify(allowed.value));
  assert.deepEqual(allowed.value.files.map(row => row.name), ['index.html']);
  const completed = await complete(deniedExecution, 'D02 tool result: index.html');
  assert.equal(completed.status, 200, JSON.stringify(completed.value));
  await page.getByText('D02 tool result: index.html').first().waitFor({ timeout: 60000 });
  await memberPage.getByText('D02 tool result: index.html').first().waitFor({ timeout: 60000 });
  await snap(page, '06-owner-tool-result');
  await snap(memberPage, '07-member-tool-result');

  // Revoke: the running attempt is cancelled, and a retried mention queues nothing.
  await mention('D02 revoke probe');
  const revokedExecution = await claim('revoke probe');
  await setAccess(page, '只有你能用', 'none');
  const cancelled = await waitExecution(row => row.id === revokedExecution.id && row.status === 'cancelled',
    'cancelled by revoke', 60000);
  assert.equal(cancelled.status, 'cancelled');
  await mention('D02 retry after revoke');
  await new Promise(r => setTimeout(r, 1500));
  const active = (await executions()).filter(row =>
    row.bot_id === PARTNER && ['queued', 'running'].includes(row.status));
  assert.equal(active.length, 0, JSON.stringify(active));
  await snap(page, '08-owner-access-revoked');

  // Restore chat: a new mention queues, tools are still denied and a fresh notice appears.
  await setAccess(page, '只在群里交流', 'chat');
  await mention('D02 retry with chat only');
  const retryExecution = await claim('chat retry');
  const retryDenied = await file(retryExecution);
  assert.equal(retryDenied.status, 403, JSON.stringify(retryDenied.value));
  // Wait for the second notice itself, not merely for the first one to still be on screen.
  await memberPage.waitForFunction(
    () => document.body.innerText.split('工具调用未执行').length - 1 >= 2, null, { timeout: 60000 });
  await memberPage.getByText('D02 retry with chat only').first().waitFor({ timeout: 60000 });
  await snap(memberPage, '09-member-retry-authorization-required');
  // Allow again: the retried attempt succeeds and the group sees its result.
  await setAccess(page, '可以用工具和资料', 'tools');
  const retryAllowed = await file(retryExecution);
  assert.equal(retryAllowed.status, 200, JSON.stringify(retryAllowed.value));
  const retryDone = await complete(retryExecution, 'D02 retry result: index.html');
  assert.equal(retryDone.status, 200, JSON.stringify(retryDone.value));
  await memberPage.getByText('D02 retry result: index.html').first().waitFor({ timeout: 60000 });
  await page.getByText('D02 retry result: index.html').first().waitFor({ timeout: 60000 });
  await snap(page, '10-owner-retry-result');
  await snap(memberPage, '11-member-retry-result');

  const evidence = {
    ok: true,
    candidate: process.env.CANDIDATE_SHA || null,
    users: { owner, member },
    room: ROOM, partner: PARTNER,
    access: { initial: 'chat', denied: 'chat', allowed: 'tools', revoked: 'none',
      retried: 'chat', final: 'tools' },
    executions: {
      denied: deniedExecution.id, revoked: revokedExecution.id, retried: retryExecution.id,
      cancelled: cancelled.status,
    },
    results: {
      deniedCode: denied.value.error?.code,
      allowedFiles: allowed.value.files.map(row => row.name),
      retryAllowedFiles: retryAllowed.value.files.map(row => row.name),
      groupText: ['D02 tool result: index.html', 'D02 retry result: index.html'],
    },
    screenshots,
    controlled: 'synthetic email accounts; the runner and workspace manifest are fixtures; '
      + 'the HTTP, SQLite, group settings and rendered timeline are real',
  };
  fs.writeFileSync(path.join(EVIDENCE, 'd02.json'), JSON.stringify(evidence, null, 2));
  process.stdout.write(JSON.stringify({ ok: true, screenshots: screenshots.length,
    denied: evidence.results.deniedCode, files: evidence.results.allowedFiles }) + '\n');
} catch (error) {
  const failure = { ok: false, error: String(error), stack: error?.stack ?? null, pages: {} };
  for (const [name, target] of [['owner', page], ['member', memberPage]]) {
    if (!target) continue;
    try {
      await shot(target, '99-failure-' + name);
      failure.pages[name] = {
        url: target.url(),
        text: (await target.evaluate(() => document.body.innerText)).slice(0, 4000),
      };
    } catch (inner) {
      failure.pages[name] = { error: String(inner) };
    }
  }
  fs.writeFileSync(path.join(EVIDENCE, 'd02.json'), JSON.stringify(failure, null, 2));
  process.stdout.write(JSON.stringify({ ok: false, error: String(error) }) + '\n');
  process.exitCode = 1;
} finally {
  await browser.close();
}
