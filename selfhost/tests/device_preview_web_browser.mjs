// Real Chromium login and task-entry acceptance for the authenticated N06 file browser.
import fs from 'node:fs';
import path from 'node:path';
import assert from 'node:assert/strict';
import crypto from 'node:crypto';

const env = process.env;
const required = (name) => { const value = env[name]; if (!value) throw new Error(`missing ${name}`); return value; };
const WEB = required('WEB_URL');
const PLAYWRIGHT = required('PLAYWRIGHT_CORE');
const CHROME = required('CHROME_BIN');
const EVIDENCE = required('EVIDENCE');
const MODE = env.MODE || 'normal';
const TOKEN_A = required('TOKEN_A');
const TOKEN_B = required('TOKEN_B');
const TASK_PHONE = required('TASK_PHONE');
const TASK_TABLET = required('TASK_TABLET');
const PHONE_SHA = required('PHONE_SHA256');
const TABLET_SHA = required('TABLET_SHA256');
const PHONE_DEST = env.PHONE_DEST || 'phone/browser-readme.txt';
const TABLET_DEST = env.TABLET_DEST || 'tablet/browser-readme.txt';
const PHONE_RECEIVED = env.PHONE_RECEIVED || '';
const TABLET_RECEIVED = env.TABLET_RECEIVED || '';

fs.mkdirSync(EVIDENCE, { recursive: true });
const result = {
  ok: false, mode: MODE, startedAt: new Date().toISOString(),
  page: {}, actions: [], checks: {}, screenshots: [], console: [], pageErrors: [],
};
function sha(bytes) { return crypto.createHash('sha256').update(bytes).digest('hex'); }
function note(name, value) { result.actions.push({ name, at: new Date().toISOString(), value }); }
async function shot(page, name) {
  const file = path.join(EVIDENCE, `web-browser-${MODE}-${name}.png`);
  await page.screenshot({ path: file, fullPage: true });
  result.screenshots.push(file);
}
async function text(page, selector) { return ((await page.locator(selector).textContent()) || '').trim(); }
async function waitText(page, selector, needle, timeout = 30_000) {
  await page.waitForFunction(({ selector, needle }) => {
    const node = document.querySelector(selector);
    return Boolean(node && node.textContent && node.textContent.includes(needle));
  }, { selector, needle }, { timeout });
}
async function errorText(page) {
  await page.waitForSelector('#error', { state: 'visible', timeout: 30_000 });
  return text(page, '#error');
}
async function login(page, token) {
  await page.goto(`${WEB}/tasks`, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('#login-token', { timeout: 30_000 });
  await page.fill('#login-token', token);
  await page.click('#login-button');
  await page.waitForSelector('#task-area:not([hidden])', { timeout: 30_000 });
}
async function openTask(page, taskId) {
  const card = page.locator(`.task[data-task-id="${taskId}"]`);
  await card.waitFor({ state: 'visible', timeout: 30_000 });
  await card.locator('button').click();
  await page.waitForSelector('#task-banner', { timeout: 30_000 });
  await page.waitForFunction(() => document.querySelector('#preview-content') !== null);
}
async function openList(page) {
  await page.waitForFunction(() => {
    const table = document.querySelector('#file-table');
    return Boolean(table && table.textContent && table.textContent.includes('readme.txt'));
  }, null, { timeout: 30_000 });
  return text(page, '#file-table');
}
async function clickReadme(page) {
  const row = page.locator('#file-table tr').filter({ hasText: 'readme.txt' }).first();
  await row.click();
  await page.waitForFunction(() => (document.querySelector('#preview-content')?.textContent || '').includes('isolated N06 workdir'), null, { timeout: 30_000 });
  return text(page, '#preview-content');
}
async function download(page, dest, expected) {
  await page.fill('#download-dest', dest);
  await page.fill('#download-expected', expected);
  await page.click('#download-button');
  await waitText(page, '#status', '状态：completed', 120_000);
  const status = await text(page, '#status');
  assert.match(status, /SHA-256：[0-9a-f]{64}/, status);
  assert.ok(status.includes(expected), status);
  return status;
}
async function verify(page) {
  await page.click('#verify-button');
  await waitText(page, '#status', 'expected_sha256', 60_000);
  return text(page, '#status');
}
async function taskCardText(page, taskId) {
  return text(page, `.task[data-task-id="${taskId}"]`);
}

const { chromium } = await import('file://' + PLAYWRIGHT);
const browser = await chromium.launch({
  executablePath: CHROME, headless: true,
  args: ['--no-sandbox', '--disable-dev-shm-usage'],
});
result.page.browser = browser.version();
const contextA = await browser.newContext({ viewport: { width: 1280, height: 900 } });
const contextB = await browser.newContext({ viewport: { width: 1280, height: 900 } });
const pageA = await contextA.newPage();
const pageB = await contextB.newPage();
for (const [name, page] of [['A', pageA], ['B', pageB]]) {
  page.on('console', (message) => { if (message.type() === 'error') result.console.push({ page: name, text: message.text() }); });
  page.on('pageerror', (error) => result.pageErrors.push({ page: name, text: String(error) }));
}

try {
  if (MODE === 'normal') {
    // Identity A: log in through the minimal Host task entry, then open its task.
    await login(pageA, TOKEN_A);
    await pageA.waitForSelector(`.task[data-task-id="${TASK_PHONE}"]`, { timeout: 30_000 });
    assert.equal(await pageA.locator(`.task[data-task-id="${TASK_TABLET}"]`).count(), 0);
    result.page.hostA = await text(pageA, '#session');
    result.page.taskCardA = await taskCardText(pageA, TASK_PHONE);
    result.checks.hostLoginA = true;
    result.checks.accountTaskIsolationA = true;
    await shot(pageA, '01-host-tasks-a');

    await openTask(pageA, TASK_PHONE);
    await waitText(pageA, '#task-banner', TASK_PHONE);
    const bannerA = await text(pageA, '#task-banner');
    assert.match(bannerA, /操作者：web-operator-a/, bannerA);
    assert.match(bannerA, /设备：web-phone/, bannerA);
    assert.match(bannerA, /任务目录：notes/, bannerA);
    assert.match(bannerA, /独立只读入口（非原版 Web）/, bannerA);
    assert.equal(await pageA.locator('#controller-select').isDisabled(), true);
    assert.equal(await pageA.locator('#target-select').isDisabled(), true);
    result.page.bannerA = bannerA;
    result.page.urlA = pageA.url();
    result.checks.taskBindingA = true;

    const phoneList = await openList(pageA);
    assert.match(phoneList, /readme\.txt/);
    assert.match(phoneList, /unicode\.txt/);
    const phonePreview = await clickReadme(pageA);
    assert.match(phonePreview, /phone isolated N06 workdir/);
    assert.match(await text(pageA, '#preview-meta'), /目标：web-phone/);
    result.checks.listPreviewA = true;
    result.checks.attributionA = true;
    await shot(pageA, '02-phone-list-preview');

    await pageA.fill('#path-input', '../outside-secret.txt');
    await pageA.click('#path-button');
    const traversal = await errorText(pageA);
    assert.match(traversal, /BAD_REQUEST|TASK_CONTEXT_MISMATCH/);
    assert.ok(!traversal.includes('SYNTHETIC OUTSIDE SECRET'));
    result.checks.traversalRejected = true;
    result.page.traversalError = traversal.split('\n')[0];
    await shot(pageA, '03-traversal-rejected');

    await pageA.fill('#path-input', 'notes');
    await pageA.click('#path-button');
    await openList(pageA);
    await clickReadme(pageA);
    result.page.downloadA = await download(pageA, PHONE_DEST, PHONE_SHA);
    result.page.verifyA = await verify(pageA);
    result.checks.downloadVerifyA = true;
    await shot(pageA, '04-download-verify-a');

    // Identity B: separate synthetic account, task and receive directory.
    await login(pageB, TOKEN_B);
    await pageB.waitForSelector(`.task[data-task-id="${TASK_TABLET}"]`, { timeout: 30_000 });
    assert.equal(await pageB.locator(`.task[data-task-id="${TASK_PHONE}"]`).count(), 0);
    result.page.hostB = await text(pageB, '#session');
    result.checks.hostLoginB = true;
    result.checks.accountTaskIsolationB = true;
    await openTask(pageB, TASK_TABLET);
    await waitText(pageB, '#task-banner', TASK_TABLET);
    assert.match(await text(pageB, '#task-banner'), /设备：web-tablet/);
    await openList(pageB);
    const tabletPreview = await clickReadme(pageB);
    assert.match(tabletPreview, /tablet isolated N06 workdir/);
    result.page.downloadB = await download(pageB, TABLET_DEST, TABLET_SHA);
    result.page.verifyB = await verify(pageB);
    result.checks.downloadVerifyB = true;
    result.checks.tabletTaskPreview = true;
    await shot(pageB, '05-tablet-task-b');

    // Guessed task/identity combinations must not expose the other directory.
    await pageA.goto(`${WEB}/?task=${encodeURIComponent(TASK_TABLET)}`, { waitUntil: 'domcontentloaded' });
    const wrongTaskA = await errorText(pageA);
    assert.match(wrongTaskA, /TASK_CONTEXT_MISMATCH|TARGET_NOT_AUTHORIZED|TASK_REQUIRED/);
    assert.ok(!wrongTaskA.includes('tablet isolated N06 workdir'));
    result.checks.wrongTaskA = true;
    result.page.wrongTaskA = wrongTaskA.split('\n')[0];
    await shot(pageA, '06-wrong-task-a');

    await pageB.goto(`${WEB}/?task=${encodeURIComponent(TASK_PHONE)}`, { waitUntil: 'domcontentloaded' });
    const wrongTaskB = await errorText(pageB);
    assert.match(wrongTaskB, /TASK_CONTEXT_MISMATCH|TARGET_NOT_AUTHORIZED|TASK_REQUIRED/);
    assert.ok(!wrongTaskB.includes('phone isolated N06 workdir'));
    result.checks.wrongTaskB = true;
    result.page.wrongTaskB = wrongTaskB.split('\n')[0];
    await shot(pageB, '07-wrong-task-b');

    // No login and no task must both fail closed.
    const contextC = await browser.newContext({ viewport: { width: 1280, height: 900 } });
    const pageC = await contextC.newPage();
    await pageC.goto(`${WEB}/?task=${encodeURIComponent(TASK_PHONE)}`, { waitUntil: 'domcontentloaded' });
    const noLogin = await errorText(pageC);
    assert.match(noLogin, /AUTHENTICATION_REQUIRED/);
    assert.ok(!noLogin.includes('phone isolated N06 workdir'));
    result.checks.noLoginRejected = true;
    result.page.noLogin = noLogin.split('\n')[0];
    await shot(pageC, '08-no-login');
    await contextC.close();

    await pageA.goto(`${WEB}/`, { waitUntil: 'domcontentloaded' });
    const noTask = await errorText(pageA);
    assert.match(noTask, /TASK_REQUIRED/);
    result.checks.noTaskRejected = true;
    result.page.noTask = noTask.split('\n')[0];
    await shot(pageA, '09-no-task');

    if (PHONE_RECEIVED) {
      const bytes = fs.readFileSync(PHONE_RECEIVED);
      assert.equal(sha(bytes), PHONE_SHA);
      result.checks.phoneReceivedSha256 = true;
      result.page.phoneReceived = { path: PHONE_RECEIVED, bytes: bytes.length, sha256: sha(bytes) };
    }
    if (TABLET_RECEIVED) {
      const bytes = fs.readFileSync(TABLET_RECEIVED);
      assert.equal(sha(bytes), TABLET_SHA);
      result.checks.tabletReceivedSha256 = true;
      result.page.tabletReceived = { path: TABLET_RECEIVED, bytes: bytes.length, sha256: sha(bytes) };
    }
    result.ok = true;
  } else if (MODE === 'revoked') {
    await login(pageA, TOKEN_A);
    await pageA.goto(`${WEB}/?task=${encodeURIComponent(TASK_PHONE)}`, { waitUntil: 'domcontentloaded' });
    const revoked = await errorText(pageA);
    assert.match(revoked, /TARGET_NOT_AUTHORIZED|TARGET_OFFLINE/);
    assert.ok(!revoked.includes('phone isolated N06 workdir'));
    result.checks.revokedTaskRejected = true;
    result.page.revokedError = revoked.split('\n')[0];
    await shot(pageA, '01-revoked-task-a');

    await login(pageB, TOKEN_B);
    await openTask(pageB, TASK_TABLET);
    await waitText(pageB, '#task-banner', TASK_TABLET);
    const tabletList = await openList(pageB);
    assert.match(tabletList, /readme\.txt/);
    await clickReadme(pageB);
    result.page.afterRevokeDownload = await download(pageB, TABLET_DEST, TABLET_SHA);
    result.checks.otherTaskStillWorks = true;
    await shot(pageB, '02-other-task-after-revoke-b');
    if (TABLET_RECEIVED) {
      const bytes = fs.readFileSync(TABLET_RECEIVED);
      assert.equal(sha(bytes), TABLET_SHA);
      result.checks.tabletReceivedSha256 = true;
      result.page.tabletReceived = { path: TABLET_RECEIVED, bytes: bytes.length, sha256: sha(bytes) };
    }
    result.ok = true;
  } else {
    throw new Error(`unknown MODE ${MODE}`);
  }
} catch (error) {
  result.error = error instanceof Error ? error.message : String(error);
  result.stack = error instanceof Error ? error.stack : undefined;
  await shot(pageA, 'failure').catch(() => {});
  process.exitCode = 1;
} finally {
  result.finishedAt = new Date().toISOString();
  const target = path.join(EVIDENCE, `web-browser-${MODE}.json`);
  fs.writeFileSync(target, JSON.stringify(result, null, 2) + '\n', { mode: 0o600 });
  fs.chmodSync(target, 0o600);
  await contextA.close().catch(() => {});
  await contextB.close().catch(() => {});
  await browser.close().catch(() => {});
}
if (!result.ok) process.exitCode = 1;
