/**
 * Control CLI for the self-hosted device preview stack.
 *
 * Everything lives in one operator-chosen work directory on local data storage:
 * chat database, account token file, gateway state, logs and pid/port files.  No
 * service is installed system-wide and every listener defaults to 127.0.0.1.
 *
 *   node selfhost/device/preview.mjs build --upstream <cindy> --deps <node_modules> --out <work>/dist
 *   node selfhost/device/preview.mjs up    --work <work> [--python python3]
 *   node selfhost/device/preview.mjs status --work <work>
 *   node selfhost/device/preview.mjs pair   --work <work> [--account 0]
 *   node selfhost/device/preview.mjs approve --work <work> --device <id>
 *   node selfhost/device/preview.mjs revoke  --work <work> --device <id>
 *   node selfhost/device/preview.mjs down   --work <work>
 *   node selfhost/device/preview.mjs file-web --work <work> --config <id>=<worker-config> [--task-context <json>] [--port 0]
 *
 * Account tokens are generated once by the selfhost chat service and stored in
 * <work>/accounts.json with mode 0600.  They are never printed by this CLI.
 */
import { spawn } from 'node:child_process';
import { closeSync, openSync } from 'node:fs';
import { chmod, mkdir, readFile, rename, rm, writeFile } from 'node:fs/promises';
import net from 'node:net';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { build } from './build.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const REPO = path.resolve(HERE, '..', '..');
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function parseArgs(argv) {
  const args = { _: [] };
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (!arg.startsWith('--')) {
      args._.push(arg);
      continue;
    }
    const name = arg.slice(2);
    const value = argv[i + 1];
    if (value === undefined || value.startsWith('--')) {
      args[name] = true;
      continue;
    }
    args[name] = value;
    i++;
  }
  return args;
}

function fail(message) {
  process.stderr.write(message + '\n');
  process.exit(1);
}

function freePort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.once('error', reject);
    server.listen(0, '127.0.0.1', () => {
      const port = server.address().port;
      server.close(() => resolve(port));
    });
  });
}

function canBind(port) {
  return new Promise((resolve) => {
    const server = net.createServer();
    server.once('error', () => resolve(false));
    server.listen({ host: '127.0.0.1', port, exclusive: true }, () => server.close(() => resolve(true)));
  });
}

async function waitPortFree(port, label, deadline = 15_000) {
  const end = Date.now() + deadline;
  while (Date.now() < end) {
    if (await canBind(port)) return;
    await sleep(150);
  }
  throw new Error(`port ${port} (${label}) is still in use; stop the previous stack or choose a new --work directory`);
}

async function readJson(file, fallback) {
  try {
    return JSON.parse(await readFile(file, 'utf8'));
  } catch (error) {
    if (error?.code === 'ENOENT') return fallback;
    throw error;
  }
}

async function writeJsonAtomic(file, value, mode = 0o600) {
  const tmp = `${file}.${process.pid}.${Date.now()}.tmp`;
  await writeFile(tmp, JSON.stringify(value, null, 2) + '\n', { mode, flag: 'w' });
  await rename(tmp, file);
}

async function waitHttp(url, { token, expect = 200, deadline = 30_000 } = {}) {
  const end = Date.now() + deadline;
  let last = '';
  while (Date.now() < end) {
    try {
      const response = await fetch(url, {
        headers: token ? { authorization: `Bearer ${token}` } : {},
        signal: AbortSignal.timeout(1_500),
      });
      if (response.status === expect) return response;
      last = `HTTP ${response.status}`;
    } catch (error) {
      last = error instanceof Error ? error.message : 'unreachable';
    }
    await sleep(100);
  }
  throw new Error(`timed out waiting for ${url}: ${last}`);
}

async function call(url, { token, method = 'GET', body } = {}) {
  const response = await fetch(url, {
    method,
    headers: {
      ...(token ? { authorization: `Bearer ${token}` } : {}),
      ...(body === undefined ? {} : { 'content-type': 'application/json' }),
    },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    signal: AbortSignal.timeout(15_000),
  });
  const parsed = await response.json().catch(() => null);
  return { ok: response.ok, status: response.status, body: parsed };
}

function pidAlive(pid) {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

function startDetached(command, args, cwd, logFile) {
  const fd = openSync(logFile, 'a');
  const child = spawn(command, args, { cwd, detached: true, stdio: ['ignore', fd, fd] });
  child.unref();
  closeSync(fd);
  return child.pid;
}

async function stopPid(pid) {
  if (!pid || !pidAlive(pid)) return 'not-running';
  try {
    process.kill(pid, 'SIGTERM');
  } catch {
    return 'not-running';
  }
  const end = Date.now() + 8_000;
  while (Date.now() < end) {
    if (!pidAlive(pid)) return 'stopped';
    await sleep(100);
  }
  try {
    process.kill(pid, 'SIGKILL');
  } catch {
    // already gone
  }
  return 'killed';
}

async function ensureAccounts(work, python, names) {
  const db = path.join(work, 'preview.sqlite');
  const file = path.join(work, 'accounts.json');
  const existing = await readJson(file, null);
  if (existing) return existing;
  const accounts = [];
  for (const name of names) {
    const result = await run(python, [
      path.join(REPO, 'selfhost', 'chat', 'server.py'), '--db', db, 'init-user', name,
    ]);
    const created = JSON.parse(result.stdout);
    accounts.push({ name, actorId: created.actorId, token: created.token });
  }
  await writeJsonAtomic(file, accounts, 0o600);
  return accounts;
}

function run(command, args) {
  return new Promise((resolve, reject) => {
    const child = spawn(command, args, { cwd: REPO, stdio: ['ignore', 'pipe', 'pipe'] });
    let stdout = '';
    let stderr = '';
    child.stdout.on('data', (chunk) => {
      stdout += chunk;
    });
    child.stderr.on('data', (chunk) => {
      stderr += chunk;
    });
    child.once('error', reject);
    child.once('close', (code) => {
      if (code !== 0) reject(new Error(`${path.basename(args[0] ?? command)} exited ${code}: ${stderr.trim()}`));
      else resolve({ stdout, stderr });
    });
  });
}

async function commandBuild(args) {
  if (!args.upstream || !args.deps || !args.out) {
    fail('usage: preview.mjs build --upstream <cindy> --deps <node_modules> --out <dist>');
  }
  const metadata = await build({
    upstream: path.resolve(args.upstream),
    deps: path.resolve(args.deps),
    out: path.resolve(args.out),
    entries: { worker: path.join(HERE, 'worker.mjs'), 'file-cli': path.join(HERE, 'file-cli.mjs'), 'file-web': path.join(HERE, 'file-web.mjs') },
    log: (line) => process.stderr.write(line + '\n'),
  });
  process.stdout.write(JSON.stringify(metadata, null, 2) + '\n');
}

// This file only controls the origins advertised to workers. The listeners stay on loopback.
async function relayEndpoints(work) {
  const name = 'relay-endpoints.json';
  const endpoints = await readJson(path.join(work, name), undefined);
  if (endpoints === undefined) return {};
  const origins = {};
  for (const key of ['relay', 'agentNet']) {
    const value = endpoints?.[key];
    if (typeof value !== 'string' || !URL.canParse(value)) fail(`${name}: missing valid ${key} HTTPS origin`);
    const url = new URL(value);
    if (url.protocol !== 'https:' || url.username || url.password || url.pathname !== '/'
        || url.search || url.hash) fail(`${name}: ${key} must be an HTTPS origin without credentials, path, query or fragment`);
    origins[key] = url.origin;
  }
  return origins;
}

async function commandUp(args) {
  if (!args.work) fail('usage: preview.mjs up --work <dir> [--python python3] [--accounts "A,B"]');
  const work = path.resolve(args.work);
  const python = args.python || 'python3';
  const dist = path.join(work, 'dist');
  await mkdir(work, { recursive: true, mode: 0o700 });
  await mkdir(path.join(work, 'logs'), { recursive: true, mode: 0o700 });
  for (const required of ['gateway.mjs', 'worker.mjs']) {
    try {
      await readFile(path.join(dist, required));
    } catch {
      fail(`missing ${path.join(dist, required)}; run preview.mjs build first`);
    }
  }
  const endpoints = await relayEndpoints(work);
  const pidsFile = path.join(work, 'pids.json');
  const existingPids = await readJson(pidsFile, null);
  if (existingPids && pidAlive(existingPids.chat?.pid) && pidAlive(existingPids.gateway?.pid)) {
    process.stdout.write(JSON.stringify({ started: false, reason: 'already-running', ...existingPids }, null, 2) + '\n');
    return;
  }
  if (existingPids) {
    // A half-dead stack would conflict with the ports we are about to reuse.
    await stopPid(existingPids.gateway?.pid);
    await stopPid(existingPids.chat?.pid);
    await rm(pidsFile, { force: true });
  }

  const accountsFile = path.join(work, 'accounts.json');
  let accounts = await readJson(accountsFile, null);
  if (!accounts) {
    const names = String(args.accounts || 'Alpha Owner,Beta Owner').split(',').map((name) => name.trim()).filter(Boolean);
    accounts = await ensureAccounts(work, python, names);
  }

  const portsFile = path.join(work, 'ports.json');
  let ports = await readJson(portsFile, null);
  if (!ports) {
    ports = {
      chat: await freePort(),
      gateway: await freePort(),
      relay: await freePort(),
      agentNet: await freePort(),
    };
    await writeJsonAtomic(portsFile, ports, 0o600);
  }

  for (const [name, port] of Object.entries(ports)) await waitPortFree(port, name);
  const chatUrl = `http://127.0.0.1:${ports.chat}`;
  const gatewayUrl = `http://127.0.0.1:${ports.gateway}`;
  const chatLog = path.join(work, 'logs', 'chat.log');
  const gatewayLog = path.join(work, 'logs', 'gateway.log');
  const chatPid = startDetached(
    python,
    [path.join(REPO, 'selfhost', 'chat', 'server.py'), '--db', path.join(work, 'preview.sqlite'), 'serve', '--port', String(ports.chat)],
    REPO,
    chatLog,
  );
  try {
    await waitHttp(`${chatUrl}/v1/me`, { token: accounts[0].token });
  } catch (error) {
    await stopPid(chatPid);
    throw error;
  }

  const gatewayConfig = {
    chatBaseUrl: chatUrl,
    stateDir: path.join(work, 'gateway-state'),
    listen: { host: '127.0.0.1', port: ports.gateway },
    relay: { host: '127.0.0.1', port: ports.relay, publicUrl: endpoints.relay, name: 'Aindy preview Device Link' },
    agentNet: { host: '127.0.0.1', port: ports.agentNet, publicUrl: endpoints.agentNet, name: 'Aindy preview Agent-Net' },
  };
  const gatewayConfigPath = path.join(work, 'gateway.config.json');
  await writeJsonAtomic(gatewayConfigPath, gatewayConfig, 0o600);
  const gatewayPid = startDetached(
    process.execPath,
    [path.join(dist, 'gateway.mjs'), '--config', gatewayConfigPath],
    REPO,
    gatewayLog,
  );
  try {
    await waitHttp(`${gatewayUrl}/v1/device/info`);
  } catch (error) {
    await stopPid(gatewayPid);
    await stopPid(chatPid);
    throw error;
  }

  const summary = {
    started: true,
    work,
    chat: { url: chatUrl, pid: chatPid, log: chatLog },
    gateway: { url: gatewayUrl, pid: gatewayPid, log: gatewayLog, config: gatewayConfigPath },
    accounts: accounts.map((account) => ({ name: account.name, actorId: account.actorId })),
    accountsFile,
    loopbackOnly: true,
  };
  await writeJsonAtomic(pidsFile, summary, 0o600);
  process.stdout.write(JSON.stringify(summary, null, 2) + '\n');
}

async function commandDown(args) {
  const work = path.resolve(args.work || '.');
  const pidsFile = path.join(work, 'pids.json');
  const summary = await readJson(pidsFile, null);
  if (!summary) {
    process.stdout.write(JSON.stringify({ stopped: false, reason: 'not-running' }) + '\n');
    return;
  }
  const gateway = await stopPid(summary.gateway?.pid);
  const chat = await stopPid(summary.chat?.pid);
  await rm(pidsFile, { force: true });
  process.stdout.write(JSON.stringify({ stopped: true, gateway, chat }) + '\n');
}

async function commandStatus(args) {
  const work = path.resolve(args.work || '.');
  const summary = await readJson(path.join(work, 'pids.json'), null);
  if (!summary) {
    process.stdout.write(JSON.stringify({ running: false, reason: 'not-running' }) + '\n');
    return;
  }
  const chat = pidAlive(summary.chat?.pid);
  const gateway = pidAlive(summary.gateway?.pid);
  let gatewayInfo = null;
  if (gateway) {
    try {
      gatewayInfo = (await (await fetch(`${summary.gateway.url}/v1/device/info`, { signal: AbortSignal.timeout(2_000) })).json());
    } catch {
      gatewayInfo = null;
    }
  }
  process.stdout.write(JSON.stringify({ running: chat && gateway, chat, gateway, gatewayInfo,
    urls: { chat: summary.chat?.url, gateway: summary.gateway?.url } }, null, 2) + '\n');
}

async function accountFor(work, selector) {
  const accounts = await readJson(path.join(work, 'accounts.json'), null);
  if (!accounts || !accounts.length) fail('accounts.json missing; run preview.mjs up first');
  if (selector === undefined) return accounts[0];
  const index = Number(selector);
  const account = Number.isInteger(index) ? accounts[index] : accounts.find((entry) => entry.name === selector);
  if (!account) fail(`unknown account ${selector}`);
  return account;
}

async function serviceUrls(work) {
  const summary = await readJson(path.join(work, 'pids.json'), null);
  if (!summary) fail('stack is not running; run preview.mjs up first');
  return summary;
}

async function commandPair(args) {
  const work = path.resolve(args.work || '.');
  const summary = await serviceUrls(work);
  const account = await accountFor(work, args.account);
  const result = await call(`${summary.gateway.url}/v1/device/pending`, { token: account.token });
  if (!result.ok) fail(`pending: ${result.status} ${result.body?.error?.code ?? ''}`);
  process.stdout.write(JSON.stringify({ account: account.name, pending: result.body.pending }, null, 2) + '\n');
}

async function commandApprove(args) {
  const work = path.resolve(args.work || '.');
  if (!args.device) fail('usage: preview.mjs approve --work <dir> --device <id>');
  const summary = await serviceUrls(work);
  const account = await accountFor(work, args.account);
  const result = await call(`${summary.gateway.url}/v1/device/authorize`, {
    token: account.token,
    method: 'POST',
    body: { deviceId: args.device },
  });
  if (!result.ok) fail(`authorize: ${result.status} ${result.body?.error?.code ?? ''}`);
  process.stdout.write(JSON.stringify(result.body, null, 2) + '\n');
}

async function commandToken(args) {
  const work = path.resolve(args.work || '.');
  if (!args.out) fail('usage: preview.mjs token --work <dir> --account <selector> --out <token-file>');
  const account = await accountFor(work, args.account);
  const target = path.resolve(args.out);
  await writeFile(target, account.token + '\n', { mode: 0o600, flag: 'w' });
  await chmod(target, 0o600);
  process.stdout.write(JSON.stringify({
    account: account.name,
    actorId: account.actorId,
    tokenFile: target,
    mode: '0600',
  }, null, 2) + '\n');
}

async function commandRevoke(args) {
  const work = path.resolve(args.work || '.');
  if (!args.device) fail('usage: preview.mjs revoke --work <dir> --device <id>');
  const summary = await serviceUrls(work);
  const account = await accountFor(work, args.account);
  const result = await call(
    `${summary.gateway.url}/v1/device/devices/${encodeURIComponent(args.device)}/revoke`,
    { token: account.token, method: 'POST' },
  );
  if (!result.ok) fail(`revoke: ${result.status} ${result.body?.error?.code ?? ''}`);
  process.stdout.write(JSON.stringify(result.body, null, 2) + '\n');
}

async function commandFile(args, rest) {
  if (!args.work) fail('usage: preview.mjs file <targets|identity|list|preview|download|verify|info> --work <dir> --controller <device> ...');
  const cli = path.join(path.resolve(args.work), 'dist', 'file-cli.mjs');
  try {
    await readFile(cli);
  } catch {
    fail(`missing ${cli}; run preview.mjs build first`);
  }
  const child = spawn(process.execPath, [cli, ...rest], { stdio: 'inherit' });
  const code = await new Promise((resolve) => child.once('exit', (value) => resolve(value ?? 1)));
  process.exitCode = code;
}

async function commandFileWeb(args, rest) {
  if (!args.work) fail('usage: preview.mjs file-web --work <dir> --config <controller-id>=<worker-config> [--config ...] [--port 0]');
  const entry = path.join(path.resolve(args.work), 'dist', 'file-web.mjs');
  try {
    await readFile(entry);
  } catch {
    fail(`missing ${entry}; run preview.mjs build first`);
  }
  const child = spawn(process.execPath, [entry, ...rest], { stdio: 'inherit' });
  const code = await new Promise((resolve) => child.once('exit', (value) => resolve(value ?? 1)));
  process.exitCode = code;
}

async function main() {
  const [command, ...rest] = process.argv.slice(2);
  const args = parseArgs(rest);
  if (command === 'build') return commandBuild(args);
  if (command === 'up') return commandUp(args);
  if (command === 'down') return commandDown(args);
  if (command === 'status') return commandStatus(args);
  if (command === 'pair') return commandPair(args);
  if (command === 'approve') return commandApprove(args);
  if (command === 'revoke') return commandRevoke(args);
  if (command === 'token') return commandToken(args);
  if (command === 'file') return commandFile(args, rest);
  if (command === 'file-web') return commandFileWeb(args, rest);
  fail(`usage: preview.mjs <build|up|down|status|pair|approve|revoke|token|file|file-web> ...`);
}

await main();
