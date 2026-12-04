/** Real Chromium M07 billing/credit/gift-card acceptance on the preview panel. */
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import net from 'node:net';
import path from 'node:path';
const here = path.dirname(new URL(import.meta.url).pathname), repo = path.resolve(here, '..', '..');
const tmp = path.resolve(process.env.CINDY_TEST_TMP || path.join(repo, '..', '..', '..', 'tmp'));
const python = process.env.CINDY_MODEL_UI_PYTHON || 'python3';
const node = process.execPath, launcher = path.join(repo, 'selfhost/deploy/preview-release.py');
const billingCli = path.join(repo, 'selfhost/models/billing_ledger_cli.py');
const chrome = process.env.CINDY_CHROME || '';
const playwright = process.env.CINDY_PLAYWRIGHT || '';
const output = process.env.CINDY_BILLING_OUTPUT || path.join(tmp, 'billing-panel-receipt.json');
const screenshot = process.env.CINDY_BILLING_SCREENSHOT || path.join(tmp, 'billing-panel.png');
if (!chrome || !playwright || !fs.existsSync(chrome) || !fs.existsSync(playwright)) throw new Error('set CINDY_CHROME and CINDY_PLAYWRIGHT to the local browser harness');
fs.mkdirSync(tmp, { recursive: true });
const home = fs.mkdtempSync(path.join(tmp, 'billing-ui-'));
const CODE = 'C000000000000001';

function port() {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.on('error', reject);
    server.listen(0, '127.0.0.1', () => {
      const value = server.address().port;
      server.close(() => resolve(value));
    });
  });
}
function run(args) {
  const result = spawnSync(python, [launcher, ...args], {
    cwd: repo, env: process.env, encoding: 'utf8', timeout: 180000, maxBuffer: 8 * 1024 * 1024,
  });
  if (result.status !== 0) throw new Error(`preview ${args[0]} failed: ${String(result.stderr || result.stdout).slice(-1000)}`);
  return JSON.parse(result.stdout.trim());
}
function seed() {
  const file = path.join(home, 'synthetic-cards.json');
  fs.writeFileSync(file, JSON.stringify({ cards: [{
    code: CODE, currency: 'CNY', amount: '25.00', faceCode: 'warm',
    senderName: 'Synthetic Sender', message: 'Synthetic test card',
    destination: 'PROMOTIONAL', claimDeadline: '2027-12-31T00:00:00Z', validityDays: 365,
  }] }));
  const result = spawnSync(python, [billingCli, 'seed', '--ledger', path.join(home, 'runner', 'billing', 'billing.sqlite'),
    '--cards', file], { cwd: repo, env: process.env, encoding: 'utf8', timeout: 120000 });
  if (result.status !== 0) throw new Error(`seed failed: ${String(result.stderr).slice(-500)}`);
  return JSON.parse(result.stdout);
}
function balanceShape(value) {
  assert.equal(value.scale, 9);
  for (const key of ['planCredits', 'purchasedCredits', 'promotionalCredits', 'available']) {
    assert.match(String(value[key]), /^(0|[1-9]\d{0,11})(?:\.\d{1,9})?$/);
  }
  assert.match(value.observedAt, /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/);
  const scaled = (text) => {
    const [whole, fraction = ''] = text.split('.');
    return BigInt(whole) * 1000000000n + BigInt(fraction.padEnd(9, '0'));
  };
  assert.equal(scaled(value.planCredits) + scaled(value.purchasedCredits) + scaled(value.promotionalCredits),
    scaled(value.available));
}

const receipt = { schemaVersion: 1, result: 'FAIL', steps: {}, requests: [], payments: 0 };
let browser;
try {
  const backend = await port(), ui = await port();
  run(['init', '--data-dir', home, '--name', 'Synthetic M07 Owner', '--port', String(backend),
    '--ui-port', String(ui), '--python', python, '--node', node, '--json']);
  receipt.seed = seed();
  const started = run(['start', '--data-dir', home, '--python', python, '--node', node, '--json']);
  assert.equal(started.ok, true);
  receipt.steps.start = true;
  const code = fs.readFileSync(started.ui.pairingCodeFile, 'utf8').trim();
  const { chromium } = await import('file://' + playwright);
  browser = await chromium.launch({ executablePath: chrome, headless: true,
    args: ['--no-sandbox', '--disable-dev-shm-usage'] });
  const page = await browser.newPage({ viewport: { width: 1280, height: 1000 } });
  page.on('request', (request) => {
    const url = request.url();
    if (!url.startsWith(started.ui.url.replace(/\/$/, ''))) receipt.requests.push(url);
    if (/pay|stripe|alipay|wechat/i.test(url)) receipt.payments += 1;
  });
  await page.goto(started.ui.url + '/', { waitUntil: 'domcontentloaded', timeout: 30000 });
  await page.locator('[data-testid=pairing-code]').fill(code);
  const login = page.waitForResponse((response) => response.url().endsWith('/api/login'));
  await page.locator('#loginButton').click();
  assert.equal((await login).status(), 200);
  receipt.steps.login = true;

  const link = page.locator('[data-testid=billing-link]');
  await link.waitFor({ state: 'visible', timeout: 30000 });
  assert.equal(await link.getAttribute('href'), '/billing');
  receipt.steps.entryLink = true;
  await Promise.all([page.waitForURL('**/billing', { timeout: 30000 }), link.click()]);
  await page.waitForFunction(() => (document.querySelector('[data-testid=billing-balance]')?.textContent || '').includes('0'), null, { timeout: 30000 });
  receipt.balanceBefore = (await page.locator('[data-testid=billing-balance]').innerText()).trim();
  assert.match(receipt.balanceBefore, /^0 积分$/);
  receipt.balanceApiBefore = await page.evaluate(async () => (await fetch('/api/billing/balance')).json());
  balanceShape(receipt.balanceApiBefore);

  async function redeem() {
    await page.evaluate(() => {
      const box = document.querySelector('[data-testid=gift-result]');
      box.hidden = true; box.classList.add('hidden'); box.textContent = ''; box.dataset.duplicate = '';
    });
    await page.locator('[data-testid=gift-code]').fill(CODE);
    await page.locator('[data-testid=gift-redeem]').click();
    await page.waitForFunction(() => {
      const box = document.querySelector('[data-testid=gift-result]');
      return box && !box.classList.contains('hidden') && box.textContent.length > 0;
    }, null, { timeout: 30000 });
    const text = await page.locator('[data-testid=gift-result]').innerText();
    return JSON.parse(text);
  }

  const first = await redeem();
  assert.equal(first.duplicate, false);
  assert.equal(first.credit.state, 'APPLIED');
  assert.equal(first.credit.amount, '25');
  assert.equal(first.balance.available, '25');
  balanceShape(first.balance);
  receipt.firstRedeem = first;
  receipt.steps.firstRedeem = true;

  const second = await redeem();
  assert.equal(second.duplicate, true);
  assert.equal(second.balance.available, '25');
  assert.equal(second.entry.entryId, first.entry.entryId);
  balanceShape(second.balance);
  receipt.secondRedeem = second;
  receipt.steps.duplicateNotCredited = true;

  await page.waitForFunction(() => document.querySelectorAll('[data-testid=billing-entry]').length === 1, null, { timeout: 30000 });
  const rows = await page.locator('[data-testid=billing-entry]').evaluateAll((nodes) => nodes.map((node) => node.innerText));
  assert.equal(rows.length, 1);
  assert.match(rows[0], /gift:C000000000000001/);
  receipt.entries = rows;
  receipt.steps.detailRows = true;

  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.waitForFunction(() => (document.querySelector('[data-testid=billing-balance]')?.textContent || '').includes('25'), null, { timeout: 30000 });
  receipt.balanceAfterReload = (await page.locator('[data-testid=billing-balance]').innerText()).trim();
  assert.match(receipt.balanceAfterReload, /^25 积分$/);
  assert.equal(await page.locator('[data-testid=billing-entry]').count(), 1);
  receipt.steps.reload = true;

  await page.screenshot({ path: screenshot, fullPage: true });
  receipt.screenshot = screenshot;
  assert.deepEqual(receipt.requests, []);
  assert.equal(receipt.payments, 0);
  receipt.steps.loopbackOnly = true;
  receipt.steps.noPayment = true;
  receipt.result = 'PASS';
} catch (error) {
  receipt.error = String(error?.message || error).slice(0, 500);
  throw error;
} finally {
  try { await browser?.close(); } catch {}
  try { spawnSync(python, [launcher, 'stop', '--data-dir', home, '--json'], { cwd: repo, env: process.env, timeout: 60000 }); } catch {}
  fs.writeFileSync(output, JSON.stringify(receipt, null, 2) + '\n', { mode: 0o600 });
}
console.log(JSON.stringify({ ok: receipt.result === 'PASS', output, screenshot, entries: receipt.entries?.length }));
