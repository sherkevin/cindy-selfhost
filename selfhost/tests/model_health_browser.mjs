/**
 * Real Chromium acceptance for the dedicated M08 model information / route /
 * health page. Starts the existing selfhost Web shell on loopback with
 * synthetic catalog/health/aux-chain fixtures and exercises the visible page:
 * pairing login -> /models -> same-name rows/specs/health -> explicit one-shot
 * fallback. The only model endpoint is the inherited approved loopback
 * DeepSeek gateway; no credential is printed or written to the receipt.
 */
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';

const here = path.dirname(new URL(import.meta.url).pathname);
const repo = path.resolve(here, '..', '..');
const tmp = path.resolve(process.env.CINDY_TEST_TMP || path.join(repo, '..', '..', '..', 'tmp'));
const python = process.env.CINDY_MODEL_UI_PYTHON || 'python3';
const chrome = process.env.CINDY_CHROME || '/media/data3/dengkw/projects/cindy-selfhost-work/verify/direct-claude-20261202/task-ui-build/dl/chrome-headless-shell-linux64/chrome-headless-shell';
const playwright = process.env.CINDY_PLAYWRIGHT || '/media/data3/dengkw/projects/cindy-selfhost-work/verify/direct-claude-20261202/worktrees/task-ui/node_modules/playwright-core/index.mjs';
const sourceProfile = process.env.CINDY_MODEL_UI_SOURCE_PROFILE || '/media/data3/dengkw/projects/cindy-selfhost-work/verify/direct-claude-20261202/tmp-models/t22-aux-v5ps1gjk/profiles/shared-owner.json';
const output = process.env.CINDY_MODEL_UI_OUTPUT || path.join(tmp, 'model-health-browser-receipt.json');
const screenshot = process.env.CINDY_MODEL_UI_SCREENSHOT || path.join(tmp, 'model-health-browser.png');

if (!fs.existsSync(chrome)) throw new Error('CINDY_CHROME is required');
if (!fs.existsSync(playwright)) throw new Error('CINDY_PLAYWRIGHT is required');
if (!fs.existsSync(sourceProfile)) throw new Error('CINDY_MODEL_UI_SOURCE_PROFILE is required');

function freePort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.on('error', reject);
    server.listen(0, '127.0.0.1', () => { const port = server.address().port; server.close(() => resolve(port)); });
  });
}
async function waitHealth(url) {
  const deadline = Date.now() + 30_000;
  for (;;) {
    try { const r = await fetch(url + '/api/health', { signal: AbortSignal.timeout(1000) }); if (r.ok) return; } catch {}
    if (Date.now() > deadline) throw new Error('preview UI did not start');
    await new Promise((resolve) => setTimeout(resolve, 150));
  }
}
const fixture = fs.mkdtempSync(path.join(tmp, 'm08-browser-'));
fs.chmodSync(fixture, 0o700);
const profiles = path.join(fixture, 'profiles'); fs.mkdirSync(profiles, { mode: 0o700 });
const profile = JSON.parse(fs.readFileSync(sourceProfile, 'utf8'));
profile.allowedModels = ['tencent-cloud/deepseek-v4.1-flash-1017', 'tencent-cloud/m08-ui-controlled-missing'];
profile.modelMatch = 'base';
fs.writeFileSync(path.join(profiles, 'shared-owner.json'), JSON.stringify(profile, null, 2) + '\n', { mode: 0o600 });
const providers = { version: 1, providers: [], presets: [] };
const providerModels = { schemaVersion: 1, providers: {
  'provider-one': [{ id: 'same-model', name: 'Same Model One', contextWindow: 1000, maxOutput: 100, efforts: ['low', 'medium'], defaultEffort: 'medium' }],
  'provider-two': [{ id: 'same-model', name: 'Same Model Two', contextWindow: 2000, maxOutput: 200, efforts: ['low', 'high'], defaultEffort: 'high' }],
  'synthetic-owner': [
    { id: 'tencent-cloud/m08-ui-controlled-missing', name: 'Controlled missing', contextWindow: 200000, maxOutput: 8192, efforts: ['low', 'medium', 'high'], defaultEffort: 'high' },
    { id: 'tencent-cloud/deepseek-v4.1-flash-1017', name: 'Authorized DeepSeek', contextWindow: 200000, maxOutput: 8192, efforts: ['low', 'medium', 'high'], defaultEffort: 'high' },
  ],
} };
const health = { schemaVersion: 1, observations: {
  'provider-one:same-model': { state: 'available', category: 'available' },
  'provider-two:same-model': { state: 'unavailable', category: 'endpoint_unreachable' },
} };
const chain = { models: [
  { providerId: 'synthetic-owner', model: 'tencent-cloud/m08-ui-controlled-missing', effort: 'high' },
  { providerId: 'synthetic-owner', model: 'tencent-cloud/deepseek-v4.1-flash-1017' },
] };
for (const [name, value] of [['providers.json', providers], ['provider-models.json', providerModels], ['health.json', health], ['chain.json', chain]]) {
  fs.writeFileSync(path.join(fixture, name), JSON.stringify(value, null, 2) + '\n', { mode: 0o600 });
}
const account = { schemaVersion: 1, kind: 'bootstrap', actorId: '11111111-2222-4333-8444-555555555555', name: 'Synthetic M08 Browser', token: 'synthetic-ui-token' };
const accountFile = path.join(fixture, 'account.json'); fs.writeFileSync(accountFile, JSON.stringify(account), { mode: 0o600 });
const code = 'm08-browser-code-20261203';
const codeFile = path.join(fixture, 'ui-code'); fs.writeFileSync(codeFile, code + '\n', { mode: 0o600 });
const serverLog = path.join(fixture, 'server.log');
const port = await freePort();
const child = spawn(process.execPath, [path.join(repo, 'selfhost/deploy/preview-ui-server.mjs'),
  '--base', 'http://127.0.0.1:1', '--port', String(port), '--account-file', accountFile, '--code-file', codeFile,
  '--model-python', python, '--model-cli', path.join(repo, 'selfhost/models/model_cli.py'),
  '--model-config-dir', profiles, '--model-profile', 'shared-owner',
  '--model-catalog', path.join(fixture, 'providers.json'), '--model-provider-models', path.join(fixture, 'provider-models.json'),
  '--model-health', path.join(fixture, 'health.json'), '--model-chain', path.join(fixture, 'chain.json'),
  '--model-state-dir', path.join(fixture, 'state'), '--model-requested-effort', 'high',
], { cwd: repo, env: process.env, stdio: ['ignore', fs.openSync(serverLog, 'w', 0o600), fs.openSync(serverLog, 'a', 0o600)] });
const base = `http://127.0.0.1:${port}`;
let browser;
const receipt = { schemaVersion: 1, result: 'FAIL', observedDate: '2026-12-03', steps: {} };
try {
  await waitHealth(base);
  const { chromium } = await import('file://' + playwright);
  browser = await chromium.launch({ executablePath: chrome, headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] });
  const page = await browser.newPage({ viewport: { width: 1360, height: 900 } });
  await page.goto(base + '/', { waitUntil: 'domcontentloaded', timeout: 30_000 });
  await page.locator('[data-testid="pairing-code"]').fill(code);
  const login = page.waitForResponse((response) => response.url().endsWith('/api/login'));
  await page.locator('#loginButton').click();
  const loginResponse = await login;
  assert.equal(loginResponse.status(), 200, 'pairing login must succeed');
  receipt.steps.login = true;
  const entry = page.locator('[data-testid="models-link"]');
  await entry.waitFor({ state: 'visible', timeout: 30_000 });
  assert.equal(await entry.getAttribute('href'), '/models');
  receipt.steps.entryLink = true;
  await Promise.all([page.waitForURL('**/models', { timeout: 30_000 }), entry.click()]);
  await page.locator('[data-testid="model-row"]').first().waitFor({ state: 'visible', timeout: 60_000 });
  const rows = await page.locator('[data-testid="model-row"]').evaluateAll((nodes) => nodes.map((node) => ({
    identity: node.dataset.identity, text: node.textContent || '',
    health: node.querySelector('[data-testid="model-health"]')?.textContent || '',
  })));
  const same = rows.filter((row) => row.identity.endsWith(':same-model'));
  assert.equal(same.length, 2, 'two same-name provider rows must be visible');
  assert.ok(same.some((row) => row.identity === 'provider-one:same-model' && row.text.includes('1000') && row.text.includes('100')));
  assert.ok(same.some((row) => row.identity === 'provider-two:same-model' && row.text.includes('2000') && row.text.includes('200')));
  assert.ok(rows.some((row) => row.health.includes('available')) && rows.some((row) => row.health.includes('unavailable')), 'health states must be visible');
  receipt.steps.catalog = true; receipt.rows = rows;
  const chainItems = await page.locator('[data-testid="chain-item"]').count();
  assert.equal(chainItems, 2, 'explicit chain must be visible');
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
  receipt.result = 'PASS';
} catch (error) {
  receipt.error = String(error?.message || error).slice(0, 500);
  throw error;
} finally {
  try { await browser?.close(); } catch {}
  try { child.kill('SIGTERM'); } catch {}
  fs.writeFileSync(output, JSON.stringify(receipt, null, 2) + '\n', { mode: 0o600 });
}
console.log(JSON.stringify({ ok: receipt.result === 'PASS', output, screenshot, rows: receipt.rows?.length || 0 }));
