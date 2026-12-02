/**
 * Browser acceptance for the fallback Web first-run guide.
 *
 * The Python test starts one isolated preview with a synthetic local account and
 * passes the URL/pairing code through the environment. This script never prints
 * or writes the pairing code; its JSON receipt contains only synthetic names,
 * group/message counts and step states.
 *
 *   CINDY_ONBOARDING_URL=http://127.0.0.1:PORT
 *   CINDY_ONBOARDING_CODE=<code>       (never printed)
 *   CINDY_ONBOARDING_MODE=setup|verify
 *   CINDY_ONBOARDING_OUTPUT=/path/on/data3/receipt.json
 *   CINDY_CHROME=/path/to/chrome-headless-shell
 *   CINDY_PLAYWRIGHT=/path/to/node_modules/playwright-core/index.mjs
 */
import fs from 'node:fs';
import path from 'node:path';

const url = process.env.CINDY_ONBOARDING_URL;
const code = process.env.CINDY_ONBOARDING_CODE || '';
const mode = process.env.CINDY_ONBOARDING_MODE || 'setup';
const output = process.env.CINDY_ONBOARDING_OUTPUT;
const realMode = process.env.CINDY_ONBOARDING_REAL === '1';
const taskText = process.env.CINDY_ONBOARDING_TASK_TEXT || '合成启动任务';
const chrome = process.env.CINDY_CHROME || '';
const playwrightEntry = process.env.CINDY_PLAYWRIGHT || '';

if (!url || !code || !output) {
  console.error('missing onboarding URL/code/output');
  process.exit(2);
}
if (!chrome || !fs.existsSync(chrome)) {
  console.error('CINDY_CHROME is required');
  process.exit(2);
}
if (!playwrightEntry || !fs.existsSync(playwrightEntry)) {
  console.error('CINDY_PLAYWRIGHT is required');
  process.exit(2);
}

const { chromium } = await import('file://' + playwrightEntry);
const browser = await chromium.launch({
  executablePath: chrome,
  headless: true,
  args: ['--no-sandbox', '--disable-dev-shm-usage'],
});
const page = await browser.newPage({ viewport: { width: 1360, height: 900 } });
const receipt = { mode, result: 'PASS', steps: {}, group: null, messages: 0, task: null };
try {
  await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 30_000 });
  await page.locator('[data-testid="pairing-code"]').fill(code);
  await page.locator('#loginButton').click();
  await page.locator('[data-testid="onboarding"]').waitFor({ state: 'visible', timeout: 30_000 });
  const nextAtLogin = (await page.locator('[data-testid="onboarding-next"]').textContent()) || '';
  receipt.steps.login = nextAtLogin.includes('下一步') || nextAtLogin.includes('就绪');
  receipt.modeBadge = (await page.locator('#modeBadge').textContent()) || '';
  if (mode === 'disconnect') {
    await page.route('**/api/preview/tasks**', (route) => route.abort());
    await page.locator('[data-group]').first().click();
    await page.waitForFunction(
      () => document.querySelector('#error')?.textContent?.includes('失败'),
      null, { timeout: 20_000 });
    receipt.disconnectObserved = true;
    await page.unroute('**/api/preview/tasks**');
    await page.locator('[data-group]').first().click();
    await page.waitForFunction(
      () => !document.querySelector('#error')?.textContent,
      null, { timeout: 20_000 });
    receipt.recovered = true;
    receipt.group = (await page.locator('#groupTitle').textContent()) || null;
  } else if (mode === 'verify') {
    await page.waitForFunction(
      () => document.querySelector('[data-testid="onboarding"]')?.textContent?.includes('首个群和伙伴已就绪'),
      null, { timeout: 20_000 });
    const text = (await page.locator('#messages').textContent()) || '';
    if (!text.includes(taskText)) throw new Error('restored task message missing');
    receipt.steps.partner = true;
    receipt.steps.group = true;
    receipt.steps.task = true;
    receipt.messages = await page.locator('.msg').count();
    receipt.group = (await page.locator('#groupTitle').textContent()) || null;
    receipt.task = 'restored';
  } else {
    if (realMode) {
      await page.locator('[data-testid="partner-name"]').fill('Chromium 真实伙伴');
      await page.locator('[data-testid="create-partner"]').click();
      await page.waitForFunction(
        () => document.querySelector('#partners')?.textContent?.includes('Chromium 真实伙伴'),
        null, { timeout: 60_000 });
      receipt.partnerAdded = true;
    } else {
      await page.locator('[data-testid="partner-name"]').fill('合成伙伴 A');
      await page.locator('[data-testid="create-partner"]').click();
      await page.waitForFunction(
        () => document.querySelector('#partners')?.textContent?.includes('合成伙伴 A'),
        null, { timeout: 20_000 });
    }
    receipt.steps.partner = true;
    const nextAfterPartner = (await page.locator('[data-testid="onboarding-next"]').textContent()) || '';
    if (!nextAfterPartner.includes('建群')) throw new Error('guide did not advance to group step');

    await page.locator('[data-testid="group-name"]').fill('首个合成群');
    if (realMode) {
      await page.locator('[data-participant]').evaluateAll(
        (nodes) => nodes.forEach((node) => { node.checked = false; }));
      await page.locator('[data-participant]').last().check();
    } else {
      await page.locator('[data-participant]').first().check();
    }
    await page.locator('[data-testid="create-group"]').click();
    await page.waitForFunction(
      () => document.querySelector('#groupTitle')?.textContent === '首个合成群',
      null, { timeout: 20_000 });
    receipt.steps.group = true;
    const nextAfterGroup = (await page.locator('[data-testid="onboarding-next"]').textContent()) || '';
    if (!nextAfterGroup.includes('合成任务')) throw new Error('guide did not advance to task step');

    if (!realMode) {
    // Ordinary chat with no recipient must not complete the task step.
    await page.locator('[data-testid="composer"]').fill('普通聊天不应推进引导');
    await page.locator('[data-testid="send"]').click();
    await page.waitForFunction(
      () => document.querySelector('#messages')?.textContent?.includes('普通聊天不应推进引导'),
      null, { timeout: 20_000 });
    if (await page.locator('[data-step="task"]').evaluate((el) => el.classList.contains('done'))) {
      throw new Error('ordinary chat advanced the task step');
    }
    receipt.ordinaryMessageDidNotAdvance = true;

    // Create a group with no partner; it must not satisfy the group step.
    await page.locator('[data-testid="group-name"]').fill('空伙伴群');
    await page.locator('[data-testid="create-group"]').click();
    await page.waitForFunction(
      () => document.querySelector('#groupTitle')?.textContent === '空伙伴群',
      null, { timeout: 20_000 });
    if (await page.locator('[data-step="group"]').evaluate((el) => el.classList.contains('done'))) {
      throw new Error('empty partner group advanced the group step');
    }
    if (!(await page.locator('[data-testid="onboarding-next"]').textContent() || '').includes('没有伙伴')) {
      throw new Error('empty partner group did not show partner guidance');
    }
    receipt.emptyPartnerGroupDidNotAdvance = true;

    // Switch back to the prepared group, then exercise switch/refresh consistency.
    await page.locator('#groups [data-group]').filter({ hasText: '首个合成群' }).click();
    await page.waitForFunction(
      () => document.querySelector('#groupTitle')?.textContent === '首个合成群'
        && document.querySelector('[data-step="group"]')?.classList.contains('done'),
      null, { timeout: 20_000 });
    await page.locator('#groups [data-group]').filter({ hasText: '空伙伴群' }).click();
    await page.waitForFunction(
      () => document.querySelector('#groupTitle')?.textContent === '空伙伴群',
      null, { timeout: 20_000 });
    if (await page.locator('[data-step="group"]').evaluate((el) => el.classList.contains('done'))) {
      throw new Error('switching to empty group kept group step done');
    }
    await page.locator('#groups [data-group]').filter({ hasText: '首个合成群' }).click();
    await page.waitForFunction(
      () => document.querySelector('#groupTitle')?.textContent === '首个合成群'
        && document.querySelector('[data-step="group"]')?.classList.contains('done'),
      null, { timeout: 20_000 });
    receipt.groupSwitchConsistent = true;
    }

    await page.locator('[data-mention]').first().check();
    await page.locator('[data-testid="composer"]').fill(taskText);
    await page.locator('[data-testid="send"]').click();
    await page.waitForFunction(
      (text) => document.querySelector('#messages')?.textContent?.includes(text),
      taskText, { timeout: 20_000 });
    await page.waitForFunction(
      () => document.querySelector('[data-testid="onboarding"]')?.textContent?.includes('首个群和伙伴已就绪'),
      null, { timeout: 20_000 });
    receipt.steps.task = true;
    if (realMode) {
      await page.waitForFunction(
        (text) => [...document.querySelectorAll('.msg')].some(
          (node) => !node.classList.contains('self') && node.textContent.includes(text)),
        taskText, { timeout: 120_000 });
      receipt.realReply = true;
      receipt.realReplyText = await page.evaluate((text) => {
        const row = [...document.querySelectorAll('.msg')].find(
          (node) => !node.classList.contains('self') && node.textContent.includes(text));
        return row ? row.textContent.trim() : '';
      }, taskText);
      receipt.task = 'real-reply';
    }
    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.locator('[data-testid="onboarding"]').waitFor({ state: 'visible', timeout: 20_000 });
    await page.waitForFunction(
      () => document.querySelector('[data-step="task"]')?.classList.contains('done'),
      null, { timeout: 20_000 });
    receipt.refreshPersisted = true;
    if (!realMode) {
      await page.locator('[data-claim]').first().click();
      await page.waitForFunction(
        () => document.querySelector('[data-complete]'),
        null, { timeout: 20_000 });
      page.on('dialog', (dialog) => dialog.accept('合成任务已完成。'));
      await page.locator('[data-complete]').first().click();
      await page.waitForFunction(
        () => document.querySelector('#messages')?.textContent?.includes('合成任务已完成。'),
        null, { timeout: 20_000 });
      receipt.task = 'completed';
    }
    receipt.messages = await page.locator('.msg').count();
    receipt.group = (await page.locator('#groupTitle').textContent()) || null;
  }
  await page.screenshot({ path: output.replace(/\.json$/, '.png'), fullPage: true });
} catch (error) {
  receipt.result = 'FAIL';
  receipt.error = error instanceof Error ? error.message : String(error);
  try { await page.screenshot({ path: output.replace(/\.json$/, '.png'), fullPage: true }); } catch {}
  console.log(JSON.stringify(receipt));
  await browser.close();
  process.exit(1);
}
fs.mkdirSync(path.dirname(output), { recursive: true, mode: 0o700 });
fs.writeFileSync(output, JSON.stringify(receipt, null, 2) + '\n', { mode: 0o600 });
console.log(JSON.stringify(receipt));
await browser.close();
