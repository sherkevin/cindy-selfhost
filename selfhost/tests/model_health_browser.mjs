/**
 * Real Chromium acceptance through the normal preview install/start path.
 *
 * It creates a synthetic preview profile with preview-release.py init, writes a
 * normal private runner/model-ui.json, starts via preview-release.py (not a
 * manually assembled node command), opens the visible /models link, and drives
 * the explicit auxiliary chain. Only the inherited approved loopback model is
 * used; no credential is printed or written to the receipt.
 */
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import net from 'node:net';
import path from 'node:path';

const here = path.dirname(new URL(import.meta.url).pathname);
const repo = path.resolve(here, '..', '..');
const tmp = path.resolve(process.env.CINDY_TEST_TMP || path.join(repo, '..', '..', '..', 'tmp'));
const python = process.env.CINDY_MODEL_UI_PYTHON || '/media/data3/dengkw/projects/cindy-selfhost-work/verify/venv/bin/python';
const preview = path.join(repo, 'selfhost/deploy/preview-release.py');
const node = process.execPath;
const chrome = process.env.CINDY_CHROME || '/media/data3/dengkw/projects/cindy-selfhost-work/verify/direct-claude-20261202/task-ui-build/dl/chrome-headless-shell-linux64/chrome-headless-shell';
const playwright = process.env.CINDY_PLAYWRIGHT || '/media/data3/dengkw/projects/cindy-selfhost-work/verify/direct-claude-20261202/worktrees/task-ui/node_modules/playwright-core/index.mjs';
const output = process.env.CINDY_MODEL_UI_OUTPUT || path.join(tmp, 'model-health-browser-receipt.json');
const screenshot = process.env.CINDY_MODEL_UI_SCREENSHOT || path.join(tmp, 'model-health-browser.png');

if (!fs.existsSync(chrome)) throw new Error('CINDY_CHROME is required');
if (!fs.existsSync(playwright)) throw new Error('CINDY_PLAYWRIGHT is required');
if (!fs.existsSync(python)) throw new Error('CINDY_MODEL_UI_PYTHON is required');

function freePort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.on('error', reject);
    server.listen(0, '127.0.0.1', () => { const port = server.address().port; server.close(() => resolve(port)); });
  });
}
function run(args, timeout = 180_000) {
  const result = spawnSync(python, [preview, ...args], {
    cwd: repo, env: process.env, encoding: 'utf8', timeout, maxBuffer: 8 * 1024 * 1024,
  });
  if (result.status !== 0) {
    throw new Error(`preview-release ${args[0]} failed: ${String(result.stderr || result.stdout).slice(-800)}`);
  }
  try { return JSON.parse(result.stdout.trim()); } catch { throw new Error(`preview-release ${args[0]} did not return JSON`); }
}
function stop(home) {
  try { spawnSync(python, [preview, 'stop', '--data-dir', home, '--json'], { cwd: repo, env: process.env, encoding: 'utf8', timeout: 60_000 }); } catch {}
}

const home = fs.mkdtempSync(path.join(tmp, 'm08-normal-'));
fs.chmodSync(home, 0o700);
const basePort = await freePort();
const uiPort = await freePort();
const receipt = { schemaVersion: 1, result: 'FAIL', observedDate: '2026-12-03', normalProductStart: true, steps: {} };
let browser;
let noHome = null;
try {
  const initialized = run(['init', '--data-dir', home, '--name', 'Synthetic M08 Normal', '--port', String(basePort), '--ui-port', String(uiPort), '--python', python, '--node', node, '--json']);
  assert.equal(initialized.ok, true, 'normal init must succeed');
  receipt.steps.init = true;
  const runnerDir = path.join(home, 'runner'); fs.mkdirSync(runnerDir, { recursive: true, mode: 0o700 }); fs.chmodSync(runnerDir, 0o700);
  const modelConfig = {
    schemaVersion: 1,
    providerId: 'synthetic-owner',
    providerName: 'Approved loopback model',
    model: 'tencent-cloud/deepseek-v4.1-flash-1017',
    allowedModels: ['tencent-cloud/deepseek-v4.1-flash-1017', 'tencent-cloud/m08-ui-controlled-missing'],
    modelMatch: 'base',
    providerModels: {
      'provider-one': [{ id: 'same-model', name: 'Same Model One', contextWindow: 1000, maxOutput: 100, efforts: ['low', 'medium'], defaultEffort: 'medium', cost: { input: 0.5, output: 1 } }],
      'provider-two': [{ id: 'same-model', name: 'Same Model Two', contextWindow: 2000, maxOutput: 200, efforts: ['low', 'high'], defaultEffort: 'high', cost: { input: 3, output: 4 } }],
      'synthetic-owner': [
        { id: 'tencent-cloud/m08-ui-controlled-missing', name: 'Controlled missing', contextWindow: 200000, maxOutput: 8192, efforts: ['low', 'medium', 'high'], defaultEffort: 'high' },
        { id: 'tencent-cloud/deepseek-v4.1-flash-1017', name: 'Authorized DeepSeek', contextWindow: 200000, maxOutput: 8192, efforts: ['low', 'medium', 'high'], defaultEffort: 'high' },
      ],
    },
    health: {
      'provider-one:same-model': { state: 'available', category: 'available' },
      'provider-two:same-model': { state: 'unavailable', category: 'endpoint_unreachable' },
    },
    prices: {
      'provider-one:same-model': { inputPerMtok: 1.25, outputPerMtok: 2.5, currency: 'USD', unit: 'per_mtok' },
    },
    chain: [
      { providerId: 'synthetic-owner', model: 'tencent-cloud/m08-ui-controlled-missing', effort: 'high' },
      { providerId: 'synthetic-owner', model: 'tencent-cloud/deepseek-v4.1-flash-1017' },
    ],
    requestedEffort: 'high',
  };
  fs.writeFileSync(path.join(runnerDir, 'model-ui.json'), JSON.stringify(modelConfig, null, 2) + '\n', { mode: 0o600 });
  const started = run(['start', '--data-dir', home, '--python', python, '--node', node, '--json']);
  assert.equal(started.ok, true, 'normal start must succeed');
  assert.equal(started.ui?.modelUi, true, 'normal start must project the model UI config');
  const url = started.ui.url;
  const code = fs.readFileSync(started.ui.pairingCodeFile, 'utf8').trim();
  receipt.steps.start = true; receipt.ui = { url, modelUi: started.ui.modelUi, configPath: path.join(runnerDir, 'model-ui.json') };
  const unauthCatalog = await fetch(url + '/api/models/catalog');
  const unauthExecute = await fetch(url + '/api/models/execute', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ prompt: 'x' }) });
  receipt.unauthorized = { catalog: unauthCatalog.status, execute: unauthExecute.status };
  assert.equal(unauthCatalog.status, 403, 'unpaired catalog access must be denied');
  assert.equal(unauthExecute.status, 403, 'unpaired execution must be denied');
  const { chromium } = await import('file://' + playwright);
  browser = await chromium.launch({ executablePath: chrome, headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] });
  const page = await browser.newPage({ viewport: { width: 1360, height: 900 } });
  await page.goto(url + '/', { waitUntil: 'domcontentloaded', timeout: 30_000 });
  await page.locator('[data-testid="pairing-code"]').fill(code);
  const login = page.waitForResponse((response) => response.url().endsWith('/api/login'));
  await page.locator('#loginButton').click();
  assert.equal((await login).status(), 200, 'pairing login must succeed');
  receipt.steps.login = true;
  const entry = page.locator('[data-testid="models-link"]');
  await entry.waitFor({ state: 'visible', timeout: 30_000 });
  assert.equal(await entry.getAttribute('href'), '/models');
  receipt.steps.entryLink = true;
  await Promise.all([page.waitForURL('**/models', { timeout: 30_000 }), entry.click()]);
  await page.locator('[data-testid="model-row"]').first().waitFor({ state: 'visible', timeout: 60_000 });
  const pricePriority = await page.locator('#catalog-summary').textContent();
  assert.match(pricePriority || '', /user-override > upstream-provider-catalog > unknown/);
  const rows = await page.locator('[data-testid="model-row"]').evaluateAll((nodes) => nodes.map((node) => ({
    identity: node.dataset.identity, text: node.textContent || '',
    health: node.querySelector('[data-testid="model-health"]')?.textContent || '',
  })));
  const same = rows.filter((row) => row.identity.endsWith(':same-model'));
  assert.equal(same.length, 2, 'two same-name provider rows must be visible');
  assert.ok(same.some((row) => row.identity === 'provider-one:same-model' && row.text.includes('1000') && row.text.includes('100')));
  assert.ok(same.some((row) => row.identity === 'provider-two:same-model' && row.text.includes('2000') && row.text.includes('200')));
  assert.ok(rows.some((row) => row.health.includes('available')) && rows.some((row) => row.health.includes('unavailable')), 'health states must be visible');
  const one = rows.find((row) => row.identity === 'provider-one:same-model');
  const two = rows.find((row) => row.identity === 'provider-two:same-model');
  assert.match(one?.text || '', /1\.25 \/ 2\.5 per_mtok/);
  assert.match(one?.text || '', /USD/);
  assert.match(one?.text || '', /source:user-override/);
  assert.match(two?.text || '', /3 \/ 4 per_mtok/);
  assert.match(two?.text || '', /currency unknown/);
  assert.match(two?.text || '', /source:upstream-provider-catalog/);
  assert.ok(rows.filter((row) => row.identity.startsWith('synthetic-owner:')).every((row) => row.text.includes('price unknown') && !row.text.includes('0.000')), 'unknown prices must not be fabricated as zero');
  receipt.steps.catalog = true; receipt.rows = rows;
  assert.equal(await page.locator('[data-testid="chain-item"]').count(), 2, 'explicit chain must be visible');
  receipt.steps.chain = true;
  await page.locator('[data-testid="model-prompt"]').fill('Reply with exactly M08_UI_OK and nothing else.');
  await page.locator('[data-testid="model-execute"]').click();
  await page.locator('[data-testid="model-result"]').waitFor({ state: 'visible', timeout: 120_000 });
  const resultText = await page.locator('[data-testid="model-result"]').textContent();
  const attempts = await page.locator('[data-testid="attempt"]').evaluateAll((nodes) => nodes.map((node) => node.textContent || ''));
  const selected = await page.locator('[data-testid="selected-effort"]').textContent();
  assert.match(resultText || '', /M08_UI_OK/);
  assert.ok(attempts.some((item) => item.includes('failed')) && attempts.some((item) => item.includes('used')), 'fallback attempts must be visible');
  assert.match(selected || '', /effort=low/);
  receipt.steps.execute = true; receipt.resultText = resultText; receipt.attempts = attempts; receipt.selectedEffort = selected;
  await page.screenshot({ path: screenshot, fullPage: true });
  receipt.screenshot = screenshot;
  receipt.steps.execute = true;
  // Default product start with no model config must show explicit guidance and
  // must not expose an executable chain or any paid model.
  noHome = fs.mkdtempSync(path.join(tmp, 'm08-no-config-'));
  fs.chmodSync(noHome, 0o700);
  const noPort = await freePort(); const noUiPort = await freePort();
  run(['init', '--data-dir', noHome, '--name', 'Synthetic M08 No Config', '--port', String(noPort), '--ui-port', String(noUiPort), '--python', python, '--node', node, '--json']);
  const noStarted = run(['start', '--data-dir', noHome, '--python', python, '--node', node, '--json']);
  assert.equal(noStarted.ui?.modelUi, false, 'no config must not enable a model chain');
  const noCode = fs.readFileSync(noStarted.ui.pairingCodeFile, 'utf8').trim();
  const noPage = await browser.newPage({ viewport: { width: 1360, height: 900 } });
  await noPage.goto(noStarted.ui.url + '/', { waitUntil: 'domcontentloaded', timeout: 30_000 });
  await noPage.locator('[data-testid="pairing-code"]').fill(noCode);
  const noLogin = noPage.waitForResponse((response) => response.url().endsWith('/api/login'));
  await noPage.locator('#loginButton').click();
  assert.equal((await noLogin).status(), 200);
  const noEntry = noPage.locator('[data-testid="models-link"]');
  await noEntry.click();
  await noPage.waitForURL('**/models', { timeout: 30_000 });
  await noPage.waitForFunction(() => (document.querySelector('#model-error')?.textContent || '').includes('尚未配置'), null, { timeout: 30_000 });
  assert.equal(await noPage.locator('[data-testid="model-execute"]').isHidden(), true);
  receipt.steps.defaultGuidance = true;
  receipt.steps.execute = true;
  receipt.result = 'PASS';
} catch (error) {
  receipt.error = String(error?.message || error).slice(0, 500);
  throw error;
} finally {
  try { await browser?.close(); } catch {}
  stop(home);
  if (noHome) stop(noHome);
  fs.writeFileSync(output, JSON.stringify(receipt, null, 2) + '\n', { mode: 0o600 });
}
console.log(JSON.stringify({ ok: receipt.result === 'PASS', output, screenshot, normalProductStart: true, rows: receipt.rows?.length || 0 }));
