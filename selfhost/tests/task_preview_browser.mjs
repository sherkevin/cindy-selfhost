/**
 * End-to-end browser smoke for the original v0.1.150 renderer on the self-hosted Web bridge.
 *
 * This is the runnable GUI proof for P07/S01/S03/S07/S09/B01 in the isolated preview. It starts
 * its own loopback-only stack:
 *
 *   private-CA HTTPS proxy → Python self-hosted Chat Server (SQLite) + loopback SMTP sink
 *   → Cindy Host (paired browser, dedicated profile) → the original built renderer in Chromium
 *
 * and drives the real UI: pair → email-code login → partner → group → invite → instruction →
 * plan task → reload → task status. It records a JSON receipt and screenshots next to the
 * database.
 *
 * Prerequisites (all local; see selfhost/docs/TASK-PREVIEW.zh-CN.md):
 *   - `pnpm --filter desktop exec vite build --config vite.renderer.config.ts`
 *   - workspace dependencies installed (`node_modules/playwright-core`, `tsx`)
 *   - a Chromium/Chrome for Testing headless-shell binary in `CINDY_CHROME`
 *   - Python 3.11+ with aiohttp (`CINDY_PYTHON`, default `python3`)
 *
 * Run:
 *   CINDY_PYTHON=<venv>/bin/python CINDY_CHROME=<chrome-headless-shell> \
 *   CINDY_PREVIEW_MODEL_RECEIPT=<sanitized models live receipt> \
 *   CINDY_TEST_TMP=/media/data3/.../tmp \
 *   node --test selfhost/tests/task_preview_browser.mjs
 *
 * The model list comes from operator configuration (the models module's sanitized live
 * receipt, or CINDY_PREVIEW_BOT_MODEL/CINDY_PREVIEW_BOT_PROVIDER). The partner is created
 * only by clicking the original roster controls; there is no preload fallback in this test.
 * The test skips (rather than failing) when the renderer build, Playwright, Chrome, openssl
 * or the operator model config is absent, and prints the missing artifact. Never uses public
 * ports or real accounts.
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import http from 'node:http';
import https from 'node:https';
import net from 'node:net';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const repo = path.resolve(here, '..', '..');
const rendererIndex = path.join(repo, 'apps/desktop/.vite/renderer/main_window/index.html');
const playwrightEntry = path.join(repo, 'node_modules/playwright-core/index.mjs');
const tsxEntry = path.join(repo, 'node_modules/tsx');
const python = process.env.CINDY_PYTHON || 'python3';
const chrome = process.env.CINDY_CHROME || '';
const tmpBase = process.env.CINDY_TEST_TMP || path.resolve(here, '..', '..', '..', '..', 'tmp');
const hasOpenssl = spawnSync('openssl', ['version'], { encoding: 'utf8' }).status === 0;

/**
 * The model list is operator configuration, never a hardcoded choice. Either the sanitized
 * live receipt from the models module (`report.provider.*`) or explicit preview env vars.
 * The values form the explicit, non-secret CINDY_SELFHOST_BOT_CATALOG passed to the Host.
 * The receipt contains no credentials; nothing here reads a secret.
 */
function operatorModelRoute() {
  let model = process.env.CINDY_PREVIEW_BOT_MODEL || '';
  let providerId = process.env.CINDY_PREVIEW_BOT_PROVIDER || '';
  let providerName = process.env.CINDY_PREVIEW_BOT_PROVIDER_NAME || '';
  const receipt = process.env.CINDY_PREVIEW_MODEL_RECEIPT;
  if (receipt && fs.existsSync(receipt)) {
    const data = JSON.parse(fs.readFileSync(receipt, 'utf8'));
    model = model || data?.report?.provider?.model || data?.model || '';
    providerId = providerId || data?.report?.provider?.providerId || '';
    providerName = providerName || data?.report?.provider?.providerName || '';
  }
  if (!model || !providerId) return null;
  return {
    harness: process.env.CINDY_PREVIEW_BOT_HARNESS || 'claude',
    providerId,
    providerName: providerName || providerId,
    model,
    modelName: process.env.CINDY_PREVIEW_BOT_MODEL_NAME || model,
  };
}

function skipReason() {
  if (!operatorModelRoute())
    return 'operator bot model catalog required: set CINDY_PREVIEW_BOT_MODEL and CINDY_PREVIEW_BOT_PROVIDER, or CINDY_PREVIEW_MODEL_RECEIPT (sanitized models receipt)';
  if (!fs.existsSync(rendererIndex))
    return 'renderer not built; run pnpm --filter desktop exec vite build --config vite.renderer.config.ts';
  if (!fs.existsSync(playwrightEntry)) return 'node_modules/playwright-core is missing; install the pinned workspace deps';
  if (!fs.existsSync(tsxEntry)) return 'node_modules/tsx is missing; install the pinned workspace deps';
  if (!chrome || !fs.existsSync(chrome))
    return 'set CINDY_CHROME to a Chromium/Chrome-for-Testing headless-shell executable';
  if (!hasOpenssl) return 'openssl is required to create the loopback TLS certificate';
  // The stock renderer's startup check requires at least one engine binary (the docs' own Web
  // test placed one); without it the splash reports "环境初始化失败" and the UI is unreachable.
  const harnessCandidates = [
    path.join(repo, 'apps/claude-code-bin', 'linux-x64', 'claude'),
    path.join(repo, 'apps/codex-package-bin', 'linux-x64', 'codex'),
    path.join(repo, 'apps/pi-bin', 'linux-x64', 'pi'),
  ];
  if (!harnessCandidates.some((candidate) => fs.existsSync(candidate)))
    return 'no engine binary for the renderer startup check (place a pinned Harness under apps/*-bin/linux-x64)';
  return false;
}

function freePort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.unref();
    server.on('error', reject);
    server.listen(0, '127.0.0.1', () => {
      const { port } = server.address();
      server.close(() => resolve(port));
    });
  });
}

async function waitForHttp(url, { timeout = 180_000, interval = 250, child, log } = {}) {
  const deadline = Date.now() + timeout;
  const tail = () => (typeof log === 'function' ? String(log() ?? '').slice(-3000) : '');
  for (;;) {
    // A bounded wait must fail on a fatal exit instead of polling a dead process until timeout.
    if (child && child.exitCode !== null) {
      throw new Error(`service exited with code ${child.exitCode} before listening: ${url}\n${tail()}`);
    }
    try {
      const response = await fetch(url, { signal: AbortSignal.timeout(3000) });
      if (response.ok) return response;
    } catch {
      // not listening yet
    }
    if (Date.now() > deadline) {
      throw new Error(`service did not start within ${timeout}ms: ${url}\n${tail()}`);
    }
    await new Promise((resolve) => setTimeout(resolve, interval));
  }
}

function run(command, args, options = {}) {
  const result = spawnSync(command, args, { encoding: 'utf8', ...options });
  if (result.status !== 0) throw new Error(`${command} failed: ${result.stderr || result.stdout}`);
  return result;
}

function makeCertificates(dir) {
  const certs = path.join(dir, 'certs');
  fs.mkdirSync(certs, { recursive: true });
  run('openssl', ['req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-keyout', path.join(certs, 'ca.key'),
    '-out', path.join(certs, 'ca.pem'), '-days', '2', '-subj', '/CN=Cindy Preview CA']);
  run('openssl', ['req', '-newkey', 'rsa:2048', '-nodes', '-keyout', path.join(certs, 'server.key'),
    '-out', path.join(certs, 'server.csr'), '-subj', '/CN=127.0.0.1']);
  const san = path.join(certs, 'san.cnf');
  fs.writeFileSync(san, 'subjectAltName=IP:127.0.0.1,DNS:localhost\n');
  run('openssl', ['x509', '-req', '-in', path.join(certs, 'server.csr'), '-CA', path.join(certs, 'ca.pem'),
    '-CAkey', path.join(certs, 'ca.key'), '-CAcreateserial', '-out', path.join(certs, 'server.pem'),
    '-days', '2', '-extfile', san]);
  return {
    ca: path.join(certs, 'ca.pem'),
    cert: path.join(certs, 'server.pem'),
    key: path.join(certs, 'server.key'),
  };
}

/** Minimal plaintext SMTP sink; the Python auth server's loopback delivery mode uses it. */
function startSmtpSink(port, outFile) {
  const messages = [];
  const server = net.createServer((socket) => {
    let buffer = '';
    let inData = false;
    let message = '';
    socket.write('220 preview-smtp\r\n');
    socket.on('data', (chunk) => {
      buffer += chunk.toString('utf8');
      for (;;) {
        const index = buffer.indexOf('\r\n');
        if (index === -1) break;
        const line = buffer.slice(0, index);
        buffer = buffer.slice(index + 2);
        if (inData) {
          if (line === '.') {
            inData = false;
            messages.push(message);
            fs.appendFileSync(outFile, message + '\n---\n');
            message = '';
            socket.write('250 OK\r\n');
          } else {
            message += line + '\n';
          }
        } else if (/^(EHLO|HELO)/i.test(line)) {
          socket.write('250-preview\r\n250 OK\r\n');
        } else if (/^(MAIL FROM|RCPT TO|RSET|NOOP)/i.test(line)) {
          socket.write('250 OK\r\n');
        } else if (/^DATA/i.test(line)) {
          inData = true;
          socket.write('354 End data\r\n');
        } else if (/^QUIT/i.test(line)) {
          socket.write('221 Bye\r\n');
          socket.end();
        } else {
          socket.write('250 OK\r\n');
        }
      }
    });
  });
  return new Promise((resolve) => server.listen(port, '127.0.0.1', () => resolve({ server, messages })));
}

/** HTTPS front for the loopback HTTP Chat Server, including WebSocket upgrades. */
function startHttpsProxy(port, targetPort, certificates) {
  const server = https.createServer(
    { cert: fs.readFileSync(certificates.cert), key: fs.readFileSync(certificates.key) },
    (request, response) => {
      const upstream = http.request({
        host: '127.0.0.1',
        port: targetPort,
        path: request.url,
        method: request.method,
        headers: { ...request.headers, host: `127.0.0.1:${targetPort}` },
      }, (reply) => {
        response.writeHead(reply.statusCode ?? 502, reply.headers);
        reply.pipe(response);
      });
      upstream.on('error', () => { if (!response.headersSent) response.writeHead(502); response.end(); });
      request.pipe(upstream);
    },
  );
  server.on('upgrade', (request, socket, head) => {
    const upstream = net.connect(targetPort, '127.0.0.1', () => {
      const headers = Object.entries(request.headers).map(([name, value]) => `${name}: ${value}`).join('\r\n');
      upstream.write(`${request.method} ${request.url} HTTP/1.1\r\n${headers}\r\n\r\n`);
      if (head?.length) upstream.write(head);
      socket.pipe(upstream);
      upstream.pipe(socket);
    });
    upstream.on('error', () => socket.destroy());
    socket.on('error', () => upstream.destroy());
  });
  return new Promise((resolve) => server.listen(port, '127.0.0.1', () => resolve(server)));
}

const stopChild = (child) => new Promise((resolve) => {
  if (!child || child.exitCode !== null) return resolve();
  child.once('exit', resolve);
  child.kill('SIGTERM');
});
const stopServer = (server) => new Promise((resolve) => server ? server.close(resolve) : resolve());

test('original renderer: pair, login, partner, group, task status over the self-hosted Web bridge', {
  skip: skipReason(),
}, async (t) => {
  fs.mkdirSync(tmpBase, { recursive: true });
  const dir = fs.mkdtempSync(path.join(tmpBase, 'task-preview-browser-'));
  const evidenceDir = path.join(dir, 'evidence');
  fs.mkdirSync(evidenceDir, { recursive: true });
  const db = path.join(dir, 'chat.sqlite');
  const mailFile = path.join(dir, 'mail.txt');
  const profile = path.join(dir, 'profile');
  const appData = path.join(dir, 'app-data');
  const endpoints = path.join(dir, 'endpoints');
  const email = 'preview@example.test';
  const evidence = { startedAt: new Date().toISOString(), renderer: rendererIndex, chrome, python };

  const ports = {
    chat: await freePort(),
    tls: await freePort(),
    smtp: await freePort(),
    host: await freePort(),
  };
  const certificates = makeCertificates(dir);
  const smtp = await startSmtpSink(ports.smtp, mailFile);
  const chat = await (async () => {
    run(python, [path.join(repo, 'selfhost/chat/server.py'), '--db', db, 'init-email', email, 'Preview owner']);
    const child = spawn(python, [path.join(repo, 'selfhost/chat/server.py'), '--db', db, 'serve', '--port', String(ports.chat)], {
      stdio: ['ignore', 'pipe', 'pipe'],
      env: {
        ...process.env,
        OPEN_CINDY_SMTP_HOST: '127.0.0.1',
        OPEN_CINDY_SMTP_MODE: 'loopback',
        OPEN_CINDY_SMTP_PORT: String(ports.smtp),
        OPEN_CINDY_SMTP_FROM: email,
      },
    });
    let stderr = '';
    child.stderr.on('data', (chunk) => { stderr += chunk; });
    await waitForHttp(`http://127.0.0.1:${ports.chat}/api/auth/providers`, { timeout: 30_000 });
    return { child, stderr: () => stderr };
  })();
  const proxy = await startHttpsProxy(ports.tls, ports.chat, certificates);

  fs.mkdirSync(endpoints, { recursive: true });
  fs.writeFileSync(path.join(endpoints, 'endpoint.global.json'),
    JSON.stringify({ authApiBaseUrl: `https://127.0.0.1:${ports.tls}` }));
  fs.writeFileSync(path.join(endpoints, 'endpoint.json'),
    JSON.stringify({ authApiBaseUrl: `https://127.0.0.1:${ports.tls}` }));

  // A local Secret Service stand-in for the disposable profile: the Host derives its safe-storage
  // key from this fixed synthetic value instead of the machine keyring. No user secret is read.
  const binDir = path.join(dir, 'bin');
  fs.mkdirSync(binDir, { recursive: true });
  fs.writeFileSync(path.join(binDir, 'secret-tool'),
    '#!/bin/sh\nif [ "$1" = "lookup" ]; then printf \'cindy-preview-local-keyring-secret\\n\'; exit 0; fi\nexit 0\n',
    { mode: 0o755 });

  // The operator passes one explicit, non-secret catalog to the Host; the renderer's normal
  // model picker reads it through the Host projection (no page-state seeding).
  const operatorRoute = operatorModelRoute();
  const host = spawn(process.execPath, [
    '--import', 'tsx',
    '--import', './apps/host/src/loaders/register-raw.mjs',
    'apps/host/src/main.ts', 'serve',
  ], {
    cwd: repo,
    stdio: ['ignore', 'pipe', 'pipe'],
    env: {
      ...process.env,
      PATH: `${binDir}${path.delimiter}${process.env.PATH ?? ''}`,
      CINDY_HOST_DATA_DIR: profile,
      CINDY_HOST_APP_DATA_DIR: appData,
      CINDY_HOST_ENDPOINT_DIR: endpoints,
      CINDY_HOST_REGION: 'global',
      CINDY_HOST_PORT: String(ports.host),
      CINDY_HOST_OWNER: 'preview-owner',
      CINDY_SELFHOST_WEB_ORIGIN: `https://127.0.0.1:${ports.tls}`,
      CINDY_SELFHOST_BOT_CATALOG: JSON.stringify([operatorRoute]),
      NODE_EXTRA_CA_CERTS: certificates.ca,
    },
  });
  let hostLog = '';
  host.stdout.on('data', (chunk) => { hostLog += chunk; });
  host.stderr.on('data', (chunk) => { hostLog += chunk; });
  t.after(async () => {
    await stopChild(host);
    await stopServer(proxy);
    await stopChild(chat.child);
    await stopServer(smtp.server);
  });
  const hostOrigin = `http://127.0.0.1:${ports.host}`;
  await waitForHttp(hostOrigin + '/health', { timeout: 600_000, child: host, log: () => hostLog });

  const { chromium } = await import('file://' + playwrightEntry);
  const browser = await chromium.launch({ executablePath: chrome, headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] });
  const page = await browser.newPage({ viewport: { width: 1280, height: 860 } });
  const failures = [];
  page.on('pageerror', (error) => failures.push('pageerror: ' + String(error).slice(0, 300)));
  page.on('console', (message) => { if (message.type() === 'error') failures.push('console: ' + message.text().slice(0, 300)); });
  const shot = async (name) => page.screenshot({ path: path.join(evidenceDir, name + '.png'), fullPage: true });
  const lastMailCode = () => {
    const matches = [...(fs.existsSync(mailFile) ? fs.readFileSync(mailFile, 'utf8') : '').matchAll(/(\d{6})/g)];
    return matches.at(-1)?.[1];
  };
  const clickText = async (texts, selector) => {
    for (const text of texts) {
      const locator = page.locator(selector).filter({ hasText: text }).first();
      try { await locator.waitFor({ state: 'visible', timeout: 8000 }); await locator.click(); return; } catch {}
    }
    throw new Error('no clickable text: ' + texts.join(' | '));
  };

  try {
    const token = fs.readFileSync(path.join(profile, 'host-api-token'), 'utf8').trim();
    const pair = await (await fetch(hostOrigin + '/web/pair', { method: 'POST', headers: { authorization: 'Bearer ' + token } })).json();
    assert.ok(pair.code, 'Host issued a browser pairing code');
    evidence.paired = true;
    evidence.operatorModel = { model: operatorRoute.model, providerId: operatorRoute.providerId,
      providerName: operatorRoute.providerName, harness: operatorRoute.harness,
      source: process.env.CINDY_PREVIEW_MODEL_RECEIPT ? 'model-receipt' : 'env',
      delivery: 'CINDY_SELFHOST_BOT_CATALOG' };

    // --- pair + email-code login through the original login page ---------------------------
    // A fresh browser profile: no localStorage or page state is seeded. The operator catalog
    // reaches the picker only through the Host projection.
    await page.goto(hostOrigin + '/#pair=' + encodeURIComponent(pair.code), { waitUntil: 'domcontentloaded' });
    await page.waitForSelector('[data-testid=login-panel-entry], [data-testid=login-panel-identifier]', { timeout: 180_000 });
    if (await page.locator('[data-testid=login-panel-entry]').count()) await page.click('[data-testid=login-entry-continue]');
    await page.waitForSelector('[data-testid=login-panel-identifier]', { timeout: 60_000 });
    await page.fill('[data-testid=login-panel-identifier] input[type=email]', email);
    await page.click('[data-testid=login-continue-button]');
    for (let i = 0; i < 20; i += 1) {
      const agree = page.locator('button').filter({ hasText: /^\s*(同意|Agree|Accept)\s*$/ }).first();
      if (await agree.count() && await agree.isVisible()) { await agree.click(); evidence.consentAccepted = true; break; }
      if (await page.locator('[data-testid=login-panel-verification]').count()) break;
      await new Promise((resolve) => setTimeout(resolve, 300));
    }
    await page.waitForSelector('[data-testid=login-panel-verification]', { timeout: 40_000 });
    let code = null;
    for (let i = 0; i < 300 && !code; i += 1) {
      code = lastMailCode();
      if (!code) await new Promise((resolve) => setTimeout(resolve, 100));
    }
    assert.ok(code, 'the loopback SMTP sink received the one-time code');
    evidence.emailCodeReceived = true;
    await page.fill('[data-testid=login-panel-verification] input', code);
    await page.click('[data-testid=login-panel-verification] button[type=submit]');
    let user = null;
    for (let i = 0; i < 180 && !user; i += 1) {
      try {
        user = await page.evaluate(() => {
          const value = window.__cindyBoot?.auth?.user;
          return value ? (value.displayName ?? value.name ?? value.id) : null;
        });
      } catch {}
      if (!user) await new Promise((resolve) => setTimeout(resolve, 500));
    }
    assert.ok(user, 'the renderer reached a signed-in account after the code');
    evidence.loggedInUser = user;
    await page.waitForLoadState('domcontentloaded').catch(() => {});
    await new Promise((resolve) => setTimeout(resolve, 1500));
    await shot('01-signed-in');

    // --- partner: the original roster dialog with the operator-configured model in effect.
    //     This witness fails if creation needs any programmatic substitute. -------------------
    const partnerName = 'Browser partner ' + Date.now().toString().slice(-6);
    await page.goto(hostOrigin + '/#/bots/roster', { waitUntil: 'domcontentloaded' });
    await page.waitForSelector('form input', { timeout: 60_000 });
    for (const text of ['我知道了', 'Got it']) {
      const dismiss = page.locator('button').filter({ hasText: text }).first();
      if (await dismiss.count() && await dismiss.isVisible()) { await dismiss.click().catch(() => {}); break; }
    }
    await page.locator('form input').first().fill(partnerName);
    // Choose the operator model through the visible selector (no pre-seed, no page patching).
    const editor = page.locator('[data-testid=bot-model-chain-editor]').first();
    await editor.waitFor({ state: 'visible', timeout: 20_000 });
    const trigger = editor.locator('button[aria-haspopup=listbox]').first();
    await trigger.click();
    // The roster uses the morph popover (no floating-panel test id); the normal listbox holds
    // the operator model rows. Click the row that shows the configured model id.
    const option = page.locator('[role=listbox]').getByText(operatorRoute.model, { exact: false }).first();
    await option.waitFor({ state: 'visible', timeout: 20_000 });
    evidence.modelOptionVisible = true;
    await option.click();
    await new Promise((resolve) => setTimeout(resolve, 500));
    const dialogText = (await page.locator('form').first().innerText()).slice(0, 1600);
    evidence.modelRowText = dialogText;
    evidence.modelVisibleInDialog = dialogText.includes(operatorRoute.model);
    evidence.modelSelectedViaPicker = evidence.modelVisibleInDialog;
    await shot('02-partner-create');
    await clickText(['Create buddy', '生成伙伴'], 'button');
    let partner = null;
    for (let i = 0; i < 100 && !partner; i += 1) {
      const partners = await page.evaluate(async () => await window.electronAPI.localDb.bots.list()).catch(() => []);
      partner = partners.find((bot) => bot.name === partnerName) ?? null;
      if (!partner) await new Promise((resolve) => setTimeout(resolve, 200));
    }
    if (!partner) {
      evidence.partnerUiError = await page.locator('[role=alert]').first().innerText().catch(() => null);
      await shot('02b-partner-failed');
      throw new Error('partner creation through the roster dialog did not complete: ' + (evidence.partnerUiError ?? 'no alert'));
    }
    evidence.partnerCreationMode = 'roster-dialog';
    evidence.partner = { id: partner.id, name: partner.name };
    await shot('02c-partner-created');

    // --- group: original create dialog, then invite the partner ---------------------------
    await page.goto(hostOrigin + '/#/bots', { waitUntil: 'domcontentloaded' });
    await new Promise((resolve) => setTimeout(resolve, 3000));
    for (const text of ['我知道了', 'Got it']) {
      const button = page.locator('button').filter({ hasText: text }).first();
      if (await button.count() && await button.isVisible()) { await button.click(); break; }
    }
    const triggers = page.locator('button[aria-label="新建"]:visible, button[aria-label="Create"]:visible');
    const triggerCount = await triggers.count();
    const groupItem = page.getByRole('menuitem', { name: /New Group Chat|新建群聊/ });
    let opened = false;
    for (let i = 0; i < triggerCount && !opened; i += 1) {
      await triggers.nth(i).click({ force: true });
      try { await groupItem.first().waitFor({ state: 'visible', timeout: 2500 }); opened = true; }
      catch { await page.keyboard.press('Escape'); }
    }
    assert.ok(opened, 'the buddies create menu opened from the sidebar header');
    await groupItem.first().click();
    const groupName = 'Browser preview project ' + Date.now().toString().slice(-5);
    const nameInput = page.locator('input[placeholder="e.g. Weekend Trip"], input[placeholder="例如：周末出游"]').first();
    await nameInput.waitFor({ state: 'visible', timeout: 15_000 });
    await nameInput.fill(groupName);
    await clickText(['Create Group Chat', '创建群聊'], 'button');
    await page.waitForURL(/#\/bots\/groups\/[0-9a-f-]{36}/i, { timeout: 30_000 });
    const groupId = /#\/bots\/groups\/([0-9a-f-]{36})/i.exec(page.url())[1];
    evidence.group = { id: groupId, name: groupName, createdVia: 'create-dialog' };
    await page.waitForSelector('[data-testid=bot-group-timeline]', { timeout: 60_000 }).catch(() => {});
    await shot('03-group-created');

    const inviteMenu = page.locator('[data-testid=chat-group-invite-menu]');
    if (!(await inviteMenu.count() && await inviteMenu.first().isVisible())) {
      await page.locator('[data-testid=chat-group-invite]').first().click();
    }
    await clickText(['Add buddies', '邀请伙伴'], '[role=menuitem]');
    await page.waitForSelector('[data-testid=chat-group-invite-bots]', { timeout: 15_000 });
    await page.locator('[data-testid=chat-group-invite-bots] [role=menuitem]').filter({ hasText: partnerName }).first().click();
    let memberNames = [];
    for (let i = 0; i < 50; i += 1) {
      memberNames = await page.evaluate(async (id) => {
        const result = await window.electronAPI.maker.getBotGroup(id);
        return result.ok ? result.group.members.map((member) => member.displayName || member.name) : [];
      }, groupId);
      if (memberNames.includes(partnerName)) break;
      await new Promise((resolve) => setTimeout(resolve, 200));
    }
    evidence.group.members = memberNames;
    assert.ok(memberNames.includes(partnerName), 'the invited partner is a group member');
    await shot('04-partner-invited');

    // --- instruction: original composer ---------------------------------------------------
    const composer = page.locator('[aria-label="Group chat message"]:visible, [aria-label="群聊消息"]:visible').first();
    await composer.waitFor({ state: 'visible', timeout: 20_000 });
    await composer.fill('Browser instruction: report the preview status.');
    await page.locator('button[aria-label="Send message"]:visible, button[aria-label="发送消息"]:visible').first().click();
    await page.waitForSelector('[data-testid=bot-group-timeline]', { timeout: 30_000 }).catch(() => {});
    let snapshot = null;
    for (let i = 0; i < 50; i += 1) {
      snapshot = await page.evaluate(async (id) => await window.electronAPI.maker.getBotGroup(id), groupId);
      if (snapshot.ok && snapshot.group.messages.some((message) => message.content.includes('Browser instruction'))) break;
      await new Promise((resolve) => setTimeout(resolve, 200));
    }
    const instruction = snapshot?.group?.messages?.find((message) => message.content.includes('Browser instruction'));
    assert.ok(instruction, 'the sent instruction is in the group history');
    evidence.instruction = { messageId: instruction.id, content: instruction.content };
    await shot('05-instruction-sent');

    // --- task: open a plan on the request (no Desktop planner in the Web preview), start it,
    //     reload the original page and read the task status from the rendered plan card ------
    const partnerId = snapshot.group.members.find((member) => member.actorKind === 'bot')?.actorId;
    assert.ok(partnerId, 'the group has a partner member');
    const plan = await page.evaluate(async ({ groupId, sourceMessageId, organizerId }) => {
      const response = await fetch('/selfhost-web/rpc', {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ action: 'planCreate', args: [{
          groupId, sourceMessageId, organizerId,
          request: 'Browser instruction: report the preview status.',
          steps: [{ botId: organizerId, task: 'Report the preview status in the project.' }],
        }] }),
      });
      return response.json();
    }, { groupId, sourceMessageId: instruction.id, organizerId: partnerId });
    assert.ok(plan.ok, 'the task plan was created: ' + JSON.stringify(plan).slice(0, 300));
    evidence.plan = { id: plan.plan.id, createdStatus: plan.plan.status };
    const started = await page.evaluate(async ({ groupId, planId }) =>
      await window.electronAPI.maker.startBotGroupPlan({ groupId, planId }), { groupId, planId: plan.plan.id });
    assert.ok(started?.ok, 'the plan started: ' + JSON.stringify(started).slice(0, 300));
    evidence.plan.started = true;

    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.waitForSelector('[data-testid=bot-group-plan]', { timeout: 60_000 });
    const planElement = page.locator('[data-testid=bot-group-plan]').first();
    evidence.plan.domStatus = await planElement.getAttribute('data-plan-status');
    evidence.plan.domKind = await planElement.getAttribute('data-plan-kind');
    evidence.plan.domText = (await planElement.innerText()).slice(0, 500);
    evidence.plan.stepInDom = await page.locator('[data-testid=bot-group-plan-step]').count();
    evidence.historyAfterReload = await page.evaluate(async (id) => {
      const result = await window.electronAPI.maker.getBotGroup(id);
      return result.ok ? {
        name: result.group.name,
        messages: result.group.messages.filter((message) => !message.deleted).map((message) => message.content || message.planId || '(card)'),
        planStatuses: result.group.plans.map((row) => row.status),
        members: result.group.members.map((member) => member.displayName || member.name),
      } : null;
    }, groupId);
    evidence.messageVisibleAfterReload = (await page.getByText('Browser instruction: report the preview status.').count()) > 0;
    await shot('06-task-status-after-reload');
    assert.ok(evidence.modelOptionVisible, 'the operator model appeared in the visible picker');
    assert.ok(evidence.modelSelectedViaPicker, 'the operator model was selected through the visible picker');
    assert.equal(evidence.partnerCreationMode, 'roster-dialog', 'the partner was created from the roster dialog');
    assert.ok(evidence.messageVisibleAfterReload, 'the persisted message is visible after reload');
    assert.equal(evidence.plan.domStatus, 'running', 'the rendered plan card reports the running task');
    assert.ok(evidence.historyAfterReload?.planStatuses.includes('running'), 'history restored the running task');
    evidence.passed = true;
  } catch (error) {
    evidence.error = String(error);
    evidence.failures = failures.slice(0, 30);
    try { await shot('99-failure'); } catch {}
    try { evidence.dom = (await page.locator('body').innerText()).slice(0, 2000); } catch {}
    throw error;
  } finally {
    evidence.finishedAt = new Date().toISOString();
    fs.writeFileSync(path.join(evidenceDir, 'browser-smoke.json'), JSON.stringify(evidence, null, 2));
    t.diagnostic(`browser evidence: ${path.join(evidenceDir, 'browser-smoke.json')}`);
    t.diagnostic(`host log: ${hostLog.slice(-2000) || '(empty)'}`);
    await browser.close();
  }
});
