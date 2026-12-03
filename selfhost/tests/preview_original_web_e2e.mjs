/**
 * Real-runner browser acceptance for P07: the original v0.1.150 Web renderer dispatches a
 * directed text task to a legitimately provisioned partner, and the existing authorized
 * preview Claude Code runner answers with a real model reply.
 *
 * The operator provisions a NEW isolated profile with the integrated preview CLI; this test
 * then starts the same Chat Server, queue, supervisor room, runner grant and preview runner
 * from that checkout, fronts the Chat Server with a private-CA HTTPS proxy, and starts this
 * branch's Host/Web renderer. It signs in through the original email-code login page, opens
 * the provisioned room with ordinary UI controls, mentions the partner with the visible
 * mention picker, sends the task, waits for the runner's completion, reloads, and reads the
 * persisted reply from the DOM.
 *
 * The approved model endpoint/token are copied only into the runner child's environment
 * (never argv, files or output). Everything is loopback with ephemeral ports.
 *
 * Requirements (skip with an actionable message when missing):
 *   CINDY_PREVIEW_LAUNCHER  integrated selfhost/deploy/preview-release.py
 *                           (defaults to <repo>/selfhost/deploy/preview-release.py)
 *   CINDY_PREVIEW_PYTHON    backend venv python (default CINDY_PYTHON or python3)
 *   CINDY_PREVIEW_CLAUDE    native Claude Code binary
 *                           (defaults to <repo>/apps/claude-code-bin/linux-x64/claude)
 *   CINDY_CHROME            Chromium/Chrome-for-Testing headless-shell
 *   inherited ANTHROPIC_BASE_URL and ANTHROPIC_AUTH_TOKEN|ANTHROPIC_API_KEY
 *   built renderer + node_modules (playwright-core, tsx) + openssl
 *
 * Run:
 *   CINDY_PREVIEW_LAUNCHER=<integration>/selfhost/deploy/preview-release.py \
 *   CINDY_PREVIEW_PYTHON=<venv>/bin/python CINDY_CHROME=<chrome> \
 *   CINDY_TEST_TMP=/media/data3/.../tmp \
 *   node --test selfhost/tests/task_preview_real_runner.mjs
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
const repo = process.env.CINDY_ORIGINAL_WEB_ASSEMBLY
  ? path.resolve(process.env.CINDY_ORIGINAL_WEB_ASSEMBLY)
  : path.resolve(here, '..', '..');
const rendererIndex = path.join(repo, 'apps/desktop/.vite/renderer/main_window/index.html');
const playwrightEntry = path.join(repo, 'node_modules/playwright-core/index.mjs');
const tsxEntry = path.join(repo, 'node_modules/tsx');
const launcher = process.env.CINDY_PREVIEW_LAUNCHER || path.join(repo, 'selfhost/deploy/preview-release.py');
const integrationRoot = path.resolve(path.dirname(launcher), '..', '..');
const chatServer = path.join(integrationRoot, 'selfhost/chat/server.py');
const previewAgent = path.join(integrationRoot, 'selfhost/runner/preview_agent.py');
const python = process.env.CINDY_PREVIEW_PYTHON || process.env.CINDY_PYTHON || 'python3';
const chrome = process.env.CINDY_CHROME || '';
const claude = process.env.CINDY_PREVIEW_CLAUDE || path.join(repo, 'apps/claude-code-bin/linux-x64/claude');
const tmpBase = process.env.CINDY_TEST_TMP || path.resolve(here, '..', '..', '..', '..', 'tmp');
const hasOpenssl = spawnSync('openssl', ['version'], { encoding: 'utf8', env: baseEnv() }).status === 0;
const modelBase = (process.env.ANTHROPIC_BASE_URL ?? '').trim();
const loginTimeout = Number(process.env.CINDY_ORIGINAL_LOGIN_TIMEOUT || 180_000);
const modelTokenKey = ['ANTHROPIC_AUTH_TOKEN', 'ANTHROPIC_API_KEY']
  .find((key) => (process.env[key] ?? '').trim());

function skipReason() {
  if (!fs.existsSync(launcher))
    return 'integrated preview CLI missing: set CINDY_PREVIEW_LAUNCHER to selfhost/deploy/preview-release.py from the integration checkout';
  if (!fs.existsSync(chatServer) || !fs.existsSync(previewAgent))
    return 'integrated preview Chat Server/runner missing next to CINDY_PREVIEW_LAUNCHER';
  if (!fs.existsSync(claude)) return 'native Claude Code binary missing: set CINDY_PREVIEW_CLAUDE';
  if (!modelBase || !modelTokenKey)
    return 'inherited approved model environment is required (ANTHROPIC_BASE_URL and ANTHROPIC_AUTH_TOKEN or ANTHROPIC_API_KEY)';
  if (!fs.existsSync(rendererIndex)) return 'renderer not built';
  if (!fs.existsSync(playwrightEntry)) return 'node_modules/playwright-core is missing';
  if (!fs.existsSync(tsxEntry)) return 'node_modules/tsx is missing';
  if (!chrome || !fs.existsSync(chrome)) return 'set CINDY_CHROME to a headless Chromium executable';
  if (!hasOpenssl) return 'openssl is required for the loopback TLS certificate';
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
    if (child && child.exitCode !== null) {
      throw new Error(`service exited with code ${child.exitCode} before listening: ${url}\n${tail()}`);
    }
    try {
      const response = await fetch(url, { signal: AbortSignal.timeout(3000) });
      if (response.ok) return response;
    } catch {}
    if (Date.now() > deadline) throw new Error(`service did not start within ${timeout}ms: ${url}\n${tail()}`);
    await new Promise((resolve) => setTimeout(resolve, interval));
  }
}

function baseEnv() {
  const env = {};
  for (const key of ['PATH', 'HOME', 'LANG', 'LC_ALL', 'TZ', 'TMPDIR', 'SYSTEMROOT', 'COMSPEC', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME', 'XDG_DATA_HOME']) {
    if (process.env[key] !== undefined) env[key] = process.env[key];
  }
  return env;
}

function run(command, args, options = {}) {
  const result = spawnSync(command, args, { encoding: 'utf8', env: baseEnv(), ...options });
  if (result.status !== 0) {
    throw new Error(`${path.basename(command)} failed: ${(result.stderr || result.stdout || '').slice(-2000)}`);
  }
  return result;
}

function makeCertificates(dir) {
  const certs = path.join(dir, 'certs');
  fs.mkdirSync(certs, { recursive: true });
  run('openssl', ['req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-keyout', path.join(certs, 'ca.key'),
    '-out', path.join(certs, 'ca.pem'), '-days', '2', '-subj', '/CN=Cindy Real Runner CA']);
  run('openssl', ['req', '-newkey', 'rsa:2048', '-nodes', '-keyout', path.join(certs, 'server.key'),
    '-out', path.join(certs, 'server.csr'), '-subj', '/CN=127.0.0.1']);
  const san = path.join(certs, 'san.cnf');
  fs.writeFileSync(san, 'subjectAltName=IP:127.0.0.1,DNS:localhost\n');
  run('openssl', ['x509', '-req', '-in', path.join(certs, 'server.csr'), '-CA', path.join(certs, 'ca.pem'),
    '-CAkey', path.join(certs, 'ca.key'), '-CAcreateserial', '-out', path.join(certs, 'server.pem'),
    '-days', '2', '-extfile', san]);
  return { ca: path.join(certs, 'ca.pem'), cert: path.join(certs, 'server.pem'), key: path.join(certs, 'server.key') };
}

function startSmtpSink(port, outFile) {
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
            fs.appendFileSync(outFile, message + '\n---\n');
            message = '';
            socket.write('250 OK\r\n');
          } else message += line + '\n';
        } else if (/^(EHLO|HELO)/i.test(line)) socket.write('250-preview\r\n250 OK\r\n');
        else if (/^(MAIL FROM|RCPT TO|RSET|NOOP)/i.test(line)) socket.write('250 OK\r\n');
        else if (/^DATA/i.test(line)) { inData = true; socket.write('354 End data\r\n'); }
        else if (/^QUIT/i.test(line)) { socket.write('221 Bye\r\n'); socket.end(); }
        else socket.write('250 OK\r\n');
      }
    });
  });
  return new Promise((resolve) => server.listen(port, '127.0.0.1', () => resolve(server)));
}

function startHttpsProxy(port, targetPort, certificates) {
  const server = https.createServer(
    { cert: fs.readFileSync(certificates.cert), key: fs.readFileSync(certificates.key) },
    (request, response) => {
      const upstream = http.request({ host: '127.0.0.1', port: targetPort, path: request.url,
        method: request.method, headers: { ...request.headers, host: `127.0.0.1:${targetPort}` } }, (reply) => {
        response.writeHead(reply.statusCode ?? 502, reply.headers);
        reply.pipe(response);
      });
      upstream.on('error', () => { if (!response.headersSent) response.writeHead(502); response.end(); });
      request.pipe(upstream);
    });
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

const stopChild = (child, graceMs = 8000) => new Promise((resolve) => {
  // A signal-killed child has exitCode === null and signalCode set; check both so a hook
  // attached after the exit event still resolves instead of waiting forever.
  if (!child || child.exitCode !== null || child.signalCode !== null) return resolve();
  let settled = false;
  const finish = () => { if (settled) return; settled = true; clearTimeout(timer); resolve(); };
  const timer = setTimeout(() => { try { child.kill('SIGKILL'); } catch {} finish(); }, graceMs);
  child.once('exit', finish);
  try { child.kill('SIGTERM'); } catch { finish(); }
});
const stopServer = (server) => new Promise((resolve) => {
  if (!server) return resolve();
  // Upgraded/kept-alive sockets are not ended by close(); terminate them so teardown cannot
  // wait forever on the browser's or Host's WebSocket.
  try { server.closeAllConnections?.(); } catch {}
  if (typeof server.closeAllConnections !== 'function') {
    for (const socket of server._connections ? [] : []) { try { socket.destroy(); } catch {} }
  }
  server.close(() => resolve());
});

test('original Web UI dispatches a directed task and reads the real preview-runner reply after refresh', {
  skip: skipReason(),
}, async (t) => {
  fs.mkdirSync(tmpBase, { recursive: true });
  const dir = fs.mkdtempSync(path.join(tmpBase, 'task-preview-real-'));
  const profile = path.join(dir, 'profile');
  const mailFile = path.join(dir, 'mail.txt');
  const evidenceDir = path.join(dir, 'evidence');
  fs.mkdirSync(evidenceDir, { recursive: true });
  const ports = { chat: await freePort(), tls: await freePort(), smtp: await freePort(), host: await freePort() };
  let uiPort = await freePort();
  const email = 'turn5-real@example.test';
  const partnerName = 'Preview partner';
  const roomName = 'Real runner room';
  const evidence = { startedAt: new Date().toISOString(), partnerName, roomName,
    modelEnv: { baseUrlPresent: Boolean(modelBase), tokenSource: modelTokenKey } };
  const certificates = makeCertificates(dir);
  const smtp = await startSmtpSink(ports.smtp, mailFile);
  let chat = null;
  let runner = null;
  let proxy = null;
  let host = null;
  let hostLog = '';
  let browser = null;
  t.after(async () => {
    await stopChild(host);
    await stopChild(runner);
    await stopServer(proxy);
    await stopChild(chat);
    await stopServer(smtp);
  });

  try {
    // 1) Operator provisioning with the integrated preview CLI: new isolated profile,
    //    bootstrap owner, named partner, project and project-scoped runner grant.
    // Booking a free port and handing it to another process is racy; the CLI checks it again.
    // Retry with fresh ports a bounded number of times when that check loses.
    let init = null;
    for (let attempt = 0; attempt < 5 && !init; attempt += 1) {
      try {
        init = run(python, [launcher, 'init', '--data-dir', profile, '--name', 'Real runner owner',
          '--port', String(ports.chat), '--ui-port', String(uiPort), '--real', '--claude', claude,
          '--partner', partnerName, '--project-name', 'Real runner project', '--json'],
          { env: baseEnv() });
      } catch (error) {
        if (!/已被占用/.test(String(error))) throw error;
        uiPort = await freePort();
        if (String(error).includes(`端口 ${ports.chat}`)) ports.chat = await freePort();
      }
    }
    assert.ok(init, 'the preview CLI could not initialize a profile on free loopback ports');
    const created = JSON.parse(init.stdout);
    assert.equal(created.ok, true, init.stdout.slice(0, 1000));
    const config = JSON.parse(fs.readFileSync(path.join(profile, 'config.json'), 'utf8'));
    const account = JSON.parse(fs.readFileSync(path.join(profile, 'account.json'), 'utf8'));
    const partner = config.real.partners[0];
    const projectId = config.real.projectId;
    evidence.projectId = projectId;
    evidence.partnerId = partner.partnerId;
    evidence.runner = { model: config.real.model, modelEnv: config.real.modelEnv,
      claude: config.real.claude, modelEnvironmentResolved: false };

    // 2) Bind a synthetic email to the same owner so the original Web login can sign in.
    run(python, [chatServer, '--db', config.database, 'bind-email', account.actorId, email],
      { env: baseEnv() });

    // 3) Same Chat Server, with a loopback SMTP sink for the sign-in code.
    chat = spawn(python, [chatServer, '--db', config.database, 'serve', '--port', String(ports.chat)], {
      cwd: path.dirname(chatServer),
      stdio: ['ignore', 'pipe', 'pipe'],
      env: { ...baseEnv(), OPEN_CINDY_SMTP_HOST: '127.0.0.1', OPEN_CINDY_SMTP_MODE: 'loopback',
        OPEN_CINDY_SMTP_PORT: String(ports.smtp), OPEN_CINDY_SMTP_FROM: email,
        OPEN_CINDY_AUTH_REGION: config.region || 'global' },
    });
    let chatLog = '';
    chat.stderr.on('data', (chunk) => { chatLog += chunk; });
    await waitForHttp(`http://127.0.0.1:${ports.chat}/api/auth/providers`, { timeout: 30_000, child: chat, log: () => chatLog });

    // 4) Existing supervisor behavior creates the project room with the provisioned partner.
    const managerToken = fs.readFileSync(config.real.managerTokenFile, 'utf8').trim();
    const roomResponse = await fetch(`http://127.0.0.1:${ports.chat}/selfhost/v1/projects/${projectId}/rooms`, {
      method: 'POST', headers: { 'content-type': 'application/json', authorization: 'Bearer ' + managerToken },
      body: JSON.stringify({ operationId: 'real-runner-room', name: roomName,
        memberIds: [partner.partnerId], leaderId: partner.partnerId }),
    });
    const room = await roomResponse.json();
    assert.ok(room.roomId, JSON.stringify(room).slice(0, 500));
    evidence.roomId = room.roomId;

    // 5) The existing authorized preview runner. Approved model refs go only into this child env.
    const runnerEnv = baseEnv();
    runnerEnv.PYTHONUNBUFFERED = '1';
    runnerEnv.PYTHONDONTWRITEBYTECODE = '1';
    runnerEnv.ANTHROPIC_BASE_URL = modelBase;
    runnerEnv[modelTokenKey] = process.env[modelTokenKey];
    const runnerLog = path.join(profile, 'logs', 'runner-1.log');
    fs.mkdirSync(path.dirname(runnerLog), { recursive: true, mode: 0o700 });
    const runnerFd = fs.openSync(runnerLog, 'a', 0o600);
    runner = spawn(python, [previewAgent, '--config', partner.runnerConfig,
      '--token-file', partner.tokenFile, '--state', partner.stateDir, '--receipt', partner.receipt], {
      cwd: integrationRoot, env: runnerEnv, stdio: ['ignore', runnerFd, runnerFd], detached: false,
    });
    evidence.runnerPid = runner.pid;

    // 6) HTTPS front for the Host's self-hosted Web bridge, then this branch's Host/renderer.
    proxy = await startHttpsProxy(ports.tls, ports.chat, certificates);
    const endpoints = path.join(dir, 'endpoints');
    fs.mkdirSync(endpoints, { recursive: true });
    const manifest = JSON.stringify({ authApiBaseUrl: `https://127.0.0.1:${ports.tls}` });
    fs.writeFileSync(path.join(endpoints, 'endpoint.global.json'), manifest);
    fs.writeFileSync(path.join(endpoints, 'endpoint.json'), manifest);
    const binDir = path.join(dir, 'bin');
    fs.mkdirSync(binDir, { recursive: true });
    fs.writeFileSync(path.join(binDir, 'secret-tool'),
      '#!/bin/sh\nif [ "$1" = "lookup" ]; then printf \'cindy-preview-local-keyring-secret\\n\'; exit 0; fi\nexit 0\n',
      { mode: 0o755 });
    const catalog = process.env.CINDY_PREVIEW_BOT_CATALOG || (() => {
      const receipt = process.env.CINDY_PREVIEW_MODEL_RECEIPT;
      if (!receipt || !fs.existsSync(receipt)) return null;
      const data = JSON.parse(fs.readFileSync(receipt, 'utf8'));
      const provider = data?.report?.provider ?? {};
      if (!provider.model || !provider.providerId) return null;
      return JSON.stringify([{ harness: 'claude', providerId: provider.providerId,
        providerName: provider.providerName || provider.providerId, model: provider.model }]);
    })();
    const hostProfile = path.join(dir, 'host-profile');
    host = spawn(process.execPath, ['--import', 'tsx', '--import', './apps/host/src/loaders/register-raw.mjs',
      'apps/host/src/main.ts', 'serve'], {
      cwd: repo, stdio: ['ignore', 'pipe', 'pipe'],
      env: { ...baseEnv(), PATH: `${binDir}${path.delimiter}${process.env.PATH ?? ''}`,
        CINDY_HOST_DATA_DIR: hostProfile, CINDY_HOST_APP_DATA_DIR: path.join(dir, 'host-app-data'),
        CINDY_HOST_ENDPOINT_DIR: endpoints, CINDY_HOST_REGION: config.region || 'global',
        CINDY_HOST_PORT: String(ports.host), CINDY_HOST_OWNER: 'real-runner-owner',
        CINDY_SELFHOST_WEB_ORIGIN: `https://127.0.0.1:${ports.tls}`,
        CINDY_HOST_WEB_DIR: path.dirname(rendererIndex),
        ...(catalog ? { CINDY_SELFHOST_BOT_CATALOG: catalog } : {}),
        NODE_EXTRA_CA_CERTS: certificates.ca },
    });
    host.stdout.on('data', (chunk) => { hostLog += chunk; });
    host.stderr.on('data', (chunk) => { hostLog += chunk; });
    const hostOrigin = `http://127.0.0.1:${ports.host}`;
    await waitForHttp(hostOrigin + '/health', { timeout: 600_000, child: host, log: () => hostLog });

    // 7) Browser: pair, email login, open the provisioned room, mention, dispatch, reload.
    const { chromium } = await import('file://' + playwrightEntry);
    browser = await chromium.launch({ executablePath: chrome, headless: true, env: baseEnv(),
      args: ['--no-sandbox', '--disable-dev-shm-usage'] });
    const page = await browser.newPage({ viewport: { width: 1280, height: 860 } });
    const failures = [];
    page.on('pageerror', (error) => failures.push('pageerror: ' + String(error).slice(0, 300)));
    page.on('console', (message) => { if (message.type() === 'error') failures.push('console: ' + message.text().slice(0, 300)); });
    const shot = (name) => page.screenshot({ path: path.join(evidenceDir, name + '.png'), fullPage: true });
    const lastCode = () => {
      try { return [...fs.readFileSync(mailFile, 'utf8').matchAll(/(\d{6})/g)].at(-1)?.[1]; } catch { return null; }
    };
    try {
      const token = fs.readFileSync(path.join(hostProfile, 'host-api-token'), 'utf8').trim();
      const pair = await (await fetch(hostOrigin + '/web/pair', { method: 'POST',
        headers: { authorization: 'Bearer ' + token } })).json();
      await page.goto(hostOrigin + '/#pair=' + encodeURIComponent(pair.code), { waitUntil: 'domcontentloaded' });
      await page.waitForSelector('[data-testid=login-panel-entry], [data-testid=login-panel-identifier]', { timeout: loginTimeout });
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
      for (let i = 0; i < 300 && !code; i += 1) { code = lastCode(); if (!code) await new Promise((resolve) => setTimeout(resolve, 100)); }
      assert.ok(code, 'the loopback SMTP sink received the sign-in code');
      await page.fill('[data-testid=login-panel-verification] input', code);
      await page.click('[data-testid=login-panel-verification] button[type=submit]');
      let user = null;
      for (let i = 0; i < 180 && !user; i += 1) {
        try { user = await page.evaluate(() => { const u = window.__cindyBoot?.auth?.user; return u ? (u.displayName ?? u.name ?? u.id) : null; }); } catch {}
        if (!user) await new Promise((resolve) => setTimeout(resolve, 500));
      }
      assert.ok(user, 'the renderer reached the signed-in owner');
      evidence.loggedInUser = user;
      await new Promise((resolve) => setTimeout(resolve, 1500));
      await shot('01-signed-in');

      await page.goto(hostOrigin + '/#/bots', { waitUntil: 'domcontentloaded' });
      await new Promise((resolve) => setTimeout(resolve, 2500));
      for (const text of ['我知道了', 'Got it']) {
        const button = page.locator('button').filter({ hasText: text }).first();
        if (await button.count() && await button.isVisible()) { await button.click().catch(() => {}); break; }
      }
      await page.keyboard.press('Escape').catch(() => {});
      await new Promise((resolve) => setTimeout(resolve, 500));
      const roomButton = page.getByRole('button', { name: roomName, exact: true }).first();
      await roomButton.waitFor({ state: 'visible', timeout: 30_000 });
      await roomButton.click();
      await page.waitForSelector('[data-testid=bot-group-timeline]', { timeout: 60_000 });
      evidence.roomOpened = true;
      await shot('02-room-open');

      // Ordinary composer + visible mention picker: the message carries a structured mention.
      const composer = page.locator('[aria-label="Group chat message"]:visible, [aria-label="群聊消息"]:visible').first();
      await composer.waitFor({ state: 'visible', timeout: 20_000 });
      await composer.click();
      await page.keyboard.type('@');
      const mentionOption = page.locator('[role=listbox] [role=option]').filter({ hasText: partnerName }).first();
      await mentionOption.waitFor({ state: 'visible', timeout: 20_000 });
      await mentionOption.click();
      const marker = 'TURN5-' + Date.now().toString(36).toUpperCase();
      const task = 'Please reply with the exact token ' + marker + ' and confirm you received this task.';
      await page.keyboard.type(' ' + task);
      await page.locator('button[aria-label="Send message"]:visible, button[aria-label="发送消息"]:visible').first().click();
      evidence.task = { marker, text: task };

      let reply = null;
      for (let i = 0; i < 240 && !reply; i += 1) {
        const snapshot = await page.evaluate(async (id) => await window.electronAPI.maker.getBotGroup(id), room.roomId).catch(() => null);
        const messages = snapshot?.ok ? snapshot.group.messages : [];
        reply = messages.find((message) => message.authorBotId === partner.partnerId && !message.isSelf
          && typeof message.content === 'string' && message.content.includes(marker)) ?? null;
        if (!reply) await new Promise((resolve) => setTimeout(resolve, 1000));
      }
      assert.ok(reply, 'the authorized runner posted a reply containing the task marker');
      evidence.reply = { messageId: reply.id, content: reply.content, authorBotId: reply.authorBotId,
        authorName: reply.authorName, sequence: reply.sequence };

      await page.reload({ waitUntil: 'domcontentloaded' });
      await page.waitForSelector('[data-testid=bot-group-timeline]', { timeout: 60_000 });
      const replyRow = page.locator(`[data-bot-group-message-id="${reply.id}"]`);
      await replyRow.waitFor({ state: 'visible', timeout: 30_000 });
      await page.getByText(/唤醒 Cindy 中|Waking Cindy/i).first().waitFor({ state: 'hidden', timeout: 90_000 });
      await replyRow.scrollIntoViewIfNeeded();
      await replyRow.click({ trial: true, timeout: 60_000 });
      // A rendered message may still be behind the startup overlay. Hit-test the task marker
      // inside this reply row, which also keeps the sender's copy of the marker out of the proof.
      await page.waitForFunction(({ id, marker }) => {
        const row = document.querySelector(`[data-bot-group-message-id="${id}"]`);
        if (!row) return false;
        const walker = document.createTreeWalker(row, NodeFilter.SHOW_TEXT);
        while (walker.nextNode()) {
          const node = walker.currentNode;
          const start = node.textContent.indexOf(marker);
          if (start < 0) continue;
          const range = document.createRange();
          range.setStart(node, start);
          range.setEnd(node, start + marker.length);
          const rect = range.getBoundingClientRect();
          const hit = document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2);
          if (rect.width && rect.height && hit && row.contains(hit)) return true;
        }
        return false;
      }, { id: reply.id, marker }, { timeout: 30_000 });
      assert.equal(await replyRow.count(), 1);
      evidence.refreshedDomMessageId = reply.id;
      evidence.refreshedDomText = await replyRow.innerText();
      assert.ok(evidence.refreshedDomText.includes(reply.content), 'the partner reply is visible in full after refresh');
      evidence.replyTextForeground = true;
      evidence.replyVisibleAfterRefresh = true;
      evidence.partnerNameVisibleAfterRefresh = (await page.locator('body').innerText()).includes(partnerName);
      await shot('03-reply-after-refresh');

      const receiptLines = fs.readFileSync(partner.receipt, 'utf8').trim().split('\n').filter(Boolean);
      const receipt = JSON.parse(receiptLines.at(-1));
      evidence.runnerReceipt = { status: receipt.status, role: receipt.role, model: receipt.model,
        harness: receipt.harness, nativeElapsedSeconds: receipt.nativeElapsedSeconds, sessionHash: receipt.sessionHash };
      assert.ok(receipt.sessionHash, 'the completed native runner reported a session hash');
      assert.equal(receipt.status, 'completed', 'the preview runner completed the turn');
      assert.equal(receipt.model, config.real.model, 'the runner used the authorized model');
      evidence.passed = true;
      t.diagnostic('real-runner evidence: ' + path.join(evidenceDir, 'real-runner.json'));
    } catch (error) {
      evidence.error = String(error);
      evidence.failures = failures.slice(0, 30);
      try { await shot('99-failure'); } catch {}
      try { evidence.dom = (await page.locator('body').innerText()).slice(0, 2500); } catch {}
      fs.writeFileSync(path.join(evidenceDir, 'host.log'), hostLog || '');
      throw error;
    } finally {
      evidence.finishedAt = new Date().toISOString();
      fs.writeFileSync(path.join(evidenceDir, 'real-runner.json'), JSON.stringify(evidence, null, 2));
      // A page with a live SSE/WSS stream can delay Playwright's graceful close; bound it and
      // terminate the browser process so the test process can exit.
      if (browser) {
        const browserProcess = browser.process?.();
        await Promise.race([
          browser.close().catch(() => {}),
          new Promise((resolve) => setTimeout(resolve, 5000)),
        ]);
        try { browserProcess?.kill('SIGKILL'); } catch {}
        browser = null;
      }
    }
  } finally {
    if (runner && runner.exitCode === null) runner.kill('SIGTERM');
    if (chat && chat.exitCode === null) chat.kill('SIGTERM');
  }
});
