#!/usr/bin/env node
/**
 * Minimal browser shell for the isolated preview.
 *
 * This is deliberately not a second chat backend and not the original renderer.
 * It reuses the existing Web group adapter
 * (apps/host/src/selfhost-web-groups.mjs) for group list, group timeline and
 * text send, and adds only the small local routes a fallback page needs for
 * partners and queued tasks. Credentials stay in this process; the page gets a
 * pairing-code session cookie and never sees the bootstrap token.
 *
 * It binds 127.0.0.1 and talks only to the loopback preview backend.
 */
import { createServer } from 'node:http';
import { readFileSync } from 'node:fs';
import { randomBytes, timingSafeEqual } from 'node:crypto';
import { execFile } from 'node:child_process';
import net from 'node:net';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import { promisify } from 'node:util';
import { MODEL_PAGE, modelCatalog, modelExecute, modelUiConfigured } from './model-health-page.mjs';
import { PROVIDER_PAGE, providerUiConfigured, listProviders, saveProvider, activateProvider, testProvider } from './provider-settings-page.mjs';
import { USAGE_PAGE, usageUiConfigured, usageList, usageSummary, usagePrices, importUsage } from './usage-price-page.mjs';
import { BILLING_PAGE, billingUiConfigured, billingBalance, billingUsage, billingEntries, previewGiftCard, redeemGiftCard, billingError } from './billing-page.mjs';
let groupAction = null;
try {
  ({ groupAction } = await import('../../apps/host/src/selfhost-web-groups.mjs'));
} catch {
  // Sparse/selfhost-only checkouts may not contain the optional Host adapter;
  // the dedicated model page remains usable and the chat routes fail closed.
}

const execFileAsync = promisify(execFile);

const HERE = path.dirname(fileURLToPath(import.meta.url));
const PAGE = path.join(HERE, 'preview-ui.html');
const ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const LOOPBACK = '127.0.0.1';

function argument(name, required = true) {
  const index = process.argv.indexOf(name);
  if (index < 0 || index + 1 >= process.argv.length) {
    if (required) throw new Error(`missing ${name}`);
    return null;
  }
  return process.argv[index + 1];
}

function fail(message) {
  process.stderr.write(`preview UI: ${message}\n`);
  process.exit(1);
}

let options;
try {
  options = {
    base: argument('--base'),
    port: Number(argument('--port')),
    accountFile: argument('--account-file'),
    codeFile: argument('--code-file'),
    realFile: argument('--real-file', false),
    dataDir: argument('--data-dir', false),
    hotAddSocket: argument('--hot-add-socket', false),
    addPartnerScript: argument('--add-partner-script', false),
    python: argument('--python', false),
    modelCatalog: argument('--model-catalog', false),
    modelProviderModels: argument('--model-provider-models', false),
    modelHealth: argument('--model-health', false),
    modelDisabled: argument('--model-disabled', false),
    modelPrices: argument('--model-prices', false),
    providerDir: argument('--provider-dir', false),
    providerStateDir: argument('--provider-state-dir', false),
    providerPython: argument('--provider-python', false),
    providerCli: argument('--provider-cli', false),
    usageDir: argument('--usage-dir', false),
    usagePrices: argument('--usage-prices', false),
    usagePython: argument('--usage-python', false),
    usageCli: argument('--usage-cli', false),
    billingDir: argument('--billing-dir', false),
    billingPython: argument('--billing-python', false),
    billingCli: argument('--billing-cli', false),
    modelConfigDir: argument('--model-config-dir', false),
    modelProfile: argument('--model-profile', false),
    modelChain: argument('--model-chain', false),
    modelStateDir: argument('--model-state-dir', false),
    modelRequestedEffort: argument('--model-requested-effort', false),
    modelPython: argument('--model-python', false),
    modelCli: argument('--model-cli', false),
  };
} catch (error) {
  fail(error.message);
}
if (!Number.isInteger(options.port) || options.port < 1 || options.port > 65535) fail('invalid --port');
if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(options.base)) fail('--base must be a loopback http origin');

let realState = null;
let managerToken = null;
if (options.realFile) {
  try {
    realState = JSON.parse(readFileSync(options.realFile, 'utf8'));
    managerToken = readFileSync(realState.managerTokenFile, 'utf8').trim();
  } catch (error) {
    fail(`cannot read real-mode state (${error.name})`);
  }
  const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
  const partners = Array.isArray(realState.partners) ? realState.partners : [];
  if (!uuid.test(String(realState.projectId ?? '')) || partners.length < 1
      || partners.length > 6
      || !partners.every((partner) => uuid.test(String(partner?.id ?? ''))
          && typeof partner?.name === 'string' && partner.name.length > 0)
      || new Set(partners.map((partner) => partner.id)).size !== partners.length
      || !managerToken.startsWith('scp_')) {
    fail('real-mode state is incomplete');
  }
  realState = { ...realState, partners };
}
const MODE = realState ? 'real' : 'test';
const REAL_PARTNER_IDS = new Set(realState ? realState.partners.map((partner) => partner.id) : []);
if (options.dataDir && options.hotAddSocket) {
  try {
    process.chdir(options.dataDir);
  } catch {
    fail('cannot enter the preview profile for the hot-add socket');
  }
}

function reloadRealPartners() {
  if (!options.realFile) return;
  const next = JSON.parse(readFileSync(options.realFile, 'utf8'));
  const partners = Array.isArray(next.partners) ? next.partners : [];
  realState = { ...realState, partners };
  REAL_PARTNER_IDS.clear();
  for (const partner of partners) REAL_PARTNER_IDS.add(partner.id);
}

let account;
let pairingCode;
try {
  account = JSON.parse(readFileSync(options.accountFile, 'utf8'));
  pairingCode = readFileSync(options.codeFile, 'utf8').trim();
} catch (error) {
  fail(`cannot read account or pairing code (${error.name})`);
}
if (!account?.token || !account?.actorId) fail('account file has no local bootstrap token');
if (pairingCode.length < 12) fail('pairing code is too short');

const sessions = new Map();
const failures = [];

function prune() {
  const now = Date.now();
  for (const [token, expires] of sessions) if (expires <= now) sessions.delete(token);
  while (failures.length && failures[0] + 60_000 < now) failures.shift();
}
function tokenFrom(request) {
  const match = /(?:^|;\s*)cindy_preview_ui=([^;]+)/.exec(request.headers.cookie ?? '');
  return match?.[1] ?? null;
}
function authenticated(request) {
  prune();
  const token = tokenFrom(request);
  return Boolean(token && sessions.has(token));
}
function sameOrigin(request) {
  const origin = request.headers.origin;
  return origin === `http://${LOOPBACK}:${options.port}` || origin === `http://localhost:${options.port}`;
}
function safeEqual(left, right) {
  const a = Buffer.from(String(left));
  const b = Buffer.from(String(right));
  return a.length === b.length && timingSafeEqual(a, b);
}
function send(response, status, value, headers = {}) {
  response.writeHead(status, {
    'content-type': 'application/json; charset=utf-8',
    'cache-control': 'no-store',
    'x-content-type-options': 'nosniff',
    ...headers,
  });
  response.end(JSON.stringify(value));
}
function failRequest(response, error) {
  const status = Number.isInteger(error?.status) ? error.status : 502;
  const code = typeof error?.code === 'string' ? error.code : 'PREVIEW_UI_REQUEST_FAILED';
  // Fixed code and message only; request bodies, tokens and message text never reach the log.
  process.stderr.write(`preview UI request failed: ${code} ${error?.message ?? ''}\n`);
  send(response, status >= 400 && status < 600 ? status : 502, { ok: false, error: { code } });
}
async function jsonBody(request, limit = 64 * 1024) {
  let size = 0;
  const chunks = [];
  for await (const chunk of request) {
    size += chunk.length;
    if (size > limit) throw Object.assign(new Error('too large'), { status: 413, code: 'PAYLOAD_TOO_LARGE' });
    chunks.push(chunk);
  }
  if (!request.headers['content-type']?.startsWith('application/json')) {
    throw Object.assign(new Error('json required'), { status: 415, code: 'INVALID_CONTENT_TYPE' });
  }
  try {
    const value = JSON.parse(Buffer.concat(chunks).toString('utf8'));
    if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('object required');
    return value;
  } catch {
    throw Object.assign(new Error('invalid json'), { status: 400, code: 'INVALID_JSON' });
  }
}
async function backend(route, method = 'GET', body = undefined, actor = undefined) {
  const headers = { authorization: `Bearer ${account.token}`, accept: 'application/json' };
  if (body !== undefined) headers['content-type'] = 'application/json';
  if (actor) headers['x-chat-actor'] = actor;
  const response = await fetch(options.base + route, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
    signal: AbortSignal.timeout(8000),
    redirect: 'error',
  });
  const text = await response.text();
  let value;
  try {
    value = text ? JSON.parse(text) : null;
  } catch {
    value = null;
  }
  if (!response.ok) {
    const error = new Error(`backend ${response.status}`);
    error.status = response.status;
    error.code = value?.error?.code ?? 'BACKEND_ERROR';
    throw error;
  }
  return value;
}
const apiRequest = (route, method = 'GET', body) => backend(route, method, body);
function operationId() {
  return randomBytes(18).toString('base64url').replace(/[+/=]/g, 'A');
}
function roomId(value) {
  if (!ID.test(String(value ?? ''))) throw Object.assign(new Error('bad room'), { status: 400, code: 'INVALID_GROUP_ID' });
  return String(value);
}
function actorId(value) {
  if (!ID.test(String(value ?? ''))) throw Object.assign(new Error('bad actor'), { status: 400, code: 'INVALID_ACTOR_ID' });
  return String(value);
}
function limitedText(value, length) {
  if (typeof value !== 'string' || !value.trim() || value.length > length) {
    throw Object.assign(new Error('bad text'), { status: 400, code: 'INVALID_PARAMS' });
  }
  return value.trim();
}

async function supervisor(route, method = 'GET', body = undefined) {
  const headers = { authorization: `Bearer ${managerToken}`, accept: 'application/json' };
  if (body !== undefined) headers['content-type'] = 'application/json';
  const response = await fetch(
    `${options.base}/selfhost/v1/projects/${realState.projectId}${route}`,
    {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout(15000),
      redirect: 'error',
    },
  );
  const text = await response.text();
  let value;
  try {
    value = text ? JSON.parse(text) : null;
  } catch {
    value = null;
  }
  if (!response.ok) {
    const error = new Error(`supervisor ${response.status}`);
    error.status = response.status;
    error.code = value?.error?.code ?? 'PROJECT_REQUEST_FAILED';
    throw error;
  }
  return value;
}

async function pageAll(route) {
  const items = [];
  let after = '0';
  for (let page = 0; page < 20; page++) {
    const separator = route.includes('?') ? '&' : '?';
    const result = await supervisor(
      `${route}${separator}limit=100&after=${encodeURIComponent(after)}`,
    );
    items.push(...(result?.items ?? []));
    if (!result?.hasMore || String(result.after) === after) break;
    after = String(result.after);
  }
  return items;
}

function realMember(member) {
  return {
    actorId: member.id,
    name: member.nickname || member.name,
    displayName: member.name,
    actorKind: member.kind,
    role: member.role,
    isSelf: false,
    real: true,
  };
}

function realMessage(message, names) {
  const text = (message.content || [])
    .filter((block) => block.type === 'text' && typeof block.text === 'string')
    .map((block) => block.text)
    .join('\n');
  const authorName = names.get(message.authorId)
    || (message.authorId === realState.publisherId ? 'External project dispatch' : 'Project member');
  return {
    id: message.id,
    sequence: Number(message.seq),
    content: text,
    authorId: message.authorId,
    authorName,
    isSelf: message.authorId === realState.publisherId,
    mentions: {
      all: message.mentionsAll === true,
      botIds: Array.isArray(message.mentions) ? message.mentions : [],
    },
    createdAt: Date.parse(message.createdAt),
    threadRootId: message.threadRootId || null,
    replyCount: message.replyCount || 0,
    real: true,
  };
}

async function realGroups() {
  const rooms = await pageAll('/rooms');
  const partners = realState.partners.map((partner) => ({
    actorId: partner.id, name: partner.name,
    actorKind: 'bot', role: 'member', isSelf: false, real: true,
  }));
  return rooms.map((room) => ({
    id: room.roomId,
    name: room.name,
    members: partners,
    leaderId: room.leaderId,
    conversationKind: 'group',
    replyMode: 'mentioned',
    selfActorId: null,
    archived: false,
    real: true,
  }));
}

async function realGroup(id) {
  const room = roomId(id);
  const detail = await supervisor(`/rooms/${room}`);
  const rows = await pageAll(`/rooms/${room}/messages`);
  const members = (detail.members || []).map(realMember);
  const names = new Map(members.map((member) => [member.actorId, member.name]));
  return {
    id: detail.room.id,
    name: detail.room.name,
    members,
    leaderId: detail.leaderId,
    messages: rows.map((message) => realMessage(message, names)),
    selfActorId: null,
    replyMode: 'mentioned',
    archived: false,
    real: true,
  };
}

async function realTasks(id) {
  const room = roomId(id);
  const rows = await pageAll(`/rooms/${room}/tasks`);
  return rows.map((task) => ({
    id: task.taskId,
    taskId: task.taskId,
    bot_id: task.targetId,
    status: task.status || task.manualState || 'unknown',
    epoch: null,
    source_message_id: task.sourceMessageId,
    execution_id: task.executionId,
    real: true,
  }));
}

async function realCreateRoom(name, participants) {
  const wanted = Array.isArray(participants) && participants.length
    ? participants : realState.partners.map((partner) => partner.id);
  if (!wanted.length || wanted.some((id) => !REAL_PARTNER_IDS.has(id))
      || new Set(wanted).size !== wanted.length) {
    throw Object.assign(new Error('only provisioned real partners are available'),
                        { status: 400, code: 'REAL_PARTNER_FIXED' });
  }
  const result = await supervisor('/rooms', 'POST', {
    operationId: operationId(),
    name,
    memberIds: wanted,
    leaderId: wanted[0],
  });
  return { roomId: result.roomId };
}

async function realSend(input) {
  const room = roomId(input?.groupId);
  const text = limitedText(input?.text, 8000);
  const detail = await supervisor(`/rooms/${room}`);
  const memberBots = (detail.members || [])
    .filter((member) => member.kind === 'bot' && REAL_PARTNER_IDS.has(member.id))
    .map((member) => member.id);
  const mentioned = Array.isArray(input?.mentions?.botIds)
    ? input.mentions.botIds : [];
  const targets = mentioned.length ? mentioned : memberBots;
  if (!targets.length || targets.some((id) => !memberBots.includes(id))
      || new Set(targets).size !== targets.length) {
    throw Object.assign(new Error('only real partners in this group are available'),
                        { status: 400, code: 'REAL_PARTNER_NOT_IN_GROUP' });
  }
  const dispatches = [];
  for (const targetId of targets) {
    const result = await supervisor(`/rooms/${room}/tasks`, 'POST', {
      operationId: operationId(),
      targetId,
      text,
    });
    dispatches.push({ partnerId: targetId, messageId: result.sourceMessageId,
                      taskId: result.taskId });
  }
  return { ok: true, real: true, dispatches };
}

function hotAddViaSocket(name) {
  return new Promise((resolve, reject) => {
    if (!options.hotAddSocket) {
      reject(Object.assign(new Error('hot add controller is unavailable'),
                           { status: 503, code: 'HOT_ADD_UNAVAILABLE' }));
      return;
    }
    const socket = net.connect({ path: options.hotAddSocket });
    let incoming = '';
    let answered = false;
    const timer = setTimeout(() => {
      socket.destroy();
      reject(Object.assign(new Error('hot add timed out'),
                           { status: 504, code: 'HOT_ADD_TIMEOUT' }));
    }, 180000);
    const finish = (error, value) => {
      if (answered) return;
      answered = true;
      clearTimeout(timer);
      socket.destroy();
      if (error) reject(error);
      else resolve(value);
    };
    socket.setEncoding('utf8');
    socket.on('connect', () => {
      socket.write(JSON.stringify({ action: 'add-partner', name }) + '\n');
    });
    socket.on('data', (chunk) => {
      incoming += chunk;
      const newline = incoming.indexOf('\n');
      if (newline < 0) return;
      try {
        const value = JSON.parse(incoming.slice(0, newline));
        if (value.ok === false) {
          finish(Object.assign(new Error('partner provisioning failed'),
                               { status: 502, code: 'PROVISIONING_FAILED' }));
        } else {
          finish(null, value);
        }
      } catch {
        finish(Object.assign(new Error('invalid controller response'),
                             { status: 502, code: 'PROVISIONING_FAILED' }));
      }
    });
    socket.on('error', () => {
      finish(Object.assign(new Error('hot add controller unavailable'),
                           { status: 503, code: 'HOT_ADD_UNAVAILABLE' }));
    });
  });
}

async function coldAddPartner(name) {
  if (!options.addPartnerScript || !options.python) {
    throw Object.assign(new Error('partner provisioning is not configured'),
                        { status: 503, code: 'HOT_ADD_UNAVAILABLE' });
  }
  let child;
  try {
    child = await execFileAsync(
      options.python,
      [options.addPartnerScript, 'add-partner', '--data-dir', options.dataDir,
       '--name', name, '--no-runner', '--json'],
      {
        timeout: 120000,
        cwd: options.dataDir,
        // Deliberately no ANTHROPIC_*: a cold add never starts a runner.
        env: {
          PATH: process.env.PATH ?? '/usr/bin:/bin',
          HOME: process.env.HOME ?? '',
          PYTHONUNBUFFERED: '1',
          PYTHONDONTWRITEBYTECODE: '1',
        },
        maxBuffer: 256 * 1024,
      },
    );
  } catch (error) {
    const detail = String(error?.stderr ?? error?.message ?? '').slice(0, 500);
    process.stderr.write(`cold add-partner failed: ${detail}\n`);
    throw Object.assign(new Error('partner provisioning failed'),
                        { status: 502, code: 'PROVISIONING_FAILED' });
  }
  try {
    return JSON.parse(child.stdout.trim());
  } catch {
    throw Object.assign(new Error('invalid partner response'),
                        { status: 502, code: 'PROVISIONING_FAILED' });
  }
}

async function addRealPartner(name) {
  let result;
  try {
    result = await hotAddViaSocket(name);
  } catch (error) {
    if (error?.code !== 'HOT_ADD_UNAVAILABLE') throw error;
    // Preserve the published cold-add behaviour with no model environment.
    result = await coldAddPartner(name);
  }
  reloadRealPartners();
  return result;
}

const server = createServer(async (request, response) => {
  try {
    if (!['127.0.0.1', 'localhost', '[::1]'].includes(new URL(`http://${request.headers.host}`).hostname)) {
      send(response, 403, { ok: false, error: { code: 'LOOPBACK_REQUIRED' } });
      return;
    }
    const url = new URL(request.url ?? '/', `http://${LOOPBACK}:${options.port}`);
    if (request.method === 'GET' && url.pathname === '/models') {
      response.writeHead(200, {
        'content-type': 'text/html; charset=utf-8',
        'cache-control': 'no-store',
        'x-content-type-options': 'nosniff',
        'x-frame-options': 'DENY',
        'referrer-policy': 'no-referrer',
        'content-security-policy': "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
      });
      response.end(readFileSync(MODEL_PAGE));
      return;
    }
    if (request.method === 'GET' && url.pathname === '/api/models/catalog') {
      if (!authenticated(request)) {
        send(response, 403, { ok: false, error: { code: 'PAIRED_REQUIRED' } });
        return;
      }
      if (!modelUiConfigured(options)) {
        send(response, 503, { ok: false, error: { code: 'MODEL_UI_UNAVAILABLE', message: '模型页尚未配置：请在 preview profile 的 runner/model-ui.json 或合法的 runner/model-settings.json 中提供模型与显式辅助链。' } });
        return;
      }
      send(response, 200, await modelCatalog(options));
      return;
    }
    if (request.method === 'POST' && url.pathname === '/api/models/execute') {
      if (!authenticated(request) || !sameOrigin(request)) {
        send(response, 403, { ok: false, error: { code: 'PAIRED_SAME_ORIGIN_REQUIRED' } });
        return;
      }
      if (!modelUiConfigured(options)) {
        send(response, 503, { ok: false, error: { code: 'MODEL_UI_UNAVAILABLE', message: '模型页尚未配置：请在 preview profile 的 runner/model-ui.json 或合法的 runner/model-settings.json 中提供模型与显式辅助链。' } });
        return;
      }
      const body = await jsonBody(request, 16 * 1024);
      const prompt = limitedText(body.prompt, 4000);
      send(response, 200, await modelExecute(options, prompt));
      return;
    }
    if (request.method === 'GET' && url.pathname === '/providers') {
      response.writeHead(200, {
        'content-type': 'text/html; charset=utf-8', 'cache-control': 'no-store',
        'x-content-type-options': 'nosniff', 'x-frame-options': 'DENY', 'referrer-policy': 'no-referrer',
        'content-security-policy': "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
      });
      response.end(readFileSync(PROVIDER_PAGE));
      return;
    }
    if (request.method === 'GET' && url.pathname === '/api/providers') {
      if (!authenticated(request)) { send(response, 403, { ok: false, error: { code: 'PAIRED_REQUIRED' } }); return; }
      if (!providerUiConfigured(options)) { send(response, 503, { ok: false, error: { code: 'PROVIDER_UI_UNAVAILABLE', message: '供应商配置页尚未配置。' } }); return; }
      send(response, 200, listProviders(options)); return;
    }
    if (request.method === 'POST' && ['/api/providers/save', '/api/providers/activate', '/api/providers/test'].includes(url.pathname)) {
      if (!authenticated(request) || !sameOrigin(request)) { send(response, 403, { ok: false, error: { code: 'PAIRED_SAME_ORIGIN_REQUIRED' } }); return; }
      if (!providerUiConfigured(options)) { send(response, 503, { ok: false, error: { code: 'PROVIDER_UI_UNAVAILABLE' } }); return; }
      const body = await jsonBody(request, 64 * 1024);
      if (url.pathname === '/api/providers/save') { send(response, 200, saveProvider(options, body)); return; }
      if (url.pathname === '/api/providers/activate') { send(response, 200, activateProvider(options, String(body.id ?? ''))); return; }
      send(response, 200, await testProvider(options, String(body.id ?? ''), body.prompt)); return;
    }
    if (request.method === 'GET' && url.pathname === '/usage') {
      response.writeHead(200, { 'content-type': 'text/html; charset=utf-8', 'cache-control': 'no-store',
        'x-content-type-options': 'nosniff', 'x-frame-options': 'DENY', 'referrer-policy': 'no-referrer',
        'content-security-policy': "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'self'; frame-ancestors 'none'" });
      response.end(readFileSync(USAGE_PAGE)); return;
    }
    if (request.method === 'GET' && ['/api/usage/list', '/api/usage/summary', '/api/usage/prices'].includes(url.pathname)) {
      if (!authenticated(request)) { send(response, 403, { ok: false, error: { code: 'PAIRED_REQUIRED' } }); return; }
      if (!usageUiConfigured(options)) { send(response, 503, { ok: false, error: { code: 'USAGE_UI_UNAVAILABLE' } }); return; }
      const query = Object.fromEntries(url.searchParams);
      if (url.pathname === '/api/usage/list') send(response, 200, await usageList(options, query));
      else if (url.pathname === '/api/usage/summary') send(response, 200, await usageSummary(options, query));
      else send(response, 200, await usagePrices(options));
      return;
    }
    if (request.method === 'POST' && url.pathname === '/api/usage/import') {
      if (!authenticated(request) || !sameOrigin(request)) { send(response, 403, { ok: false, error: { code: 'PAIRED_SAME_ORIGIN_REQUIRED' } }); return; }
      if (!usageUiConfigured(options)) { send(response, 503, { ok: false, error: { code: 'USAGE_UI_UNAVAILABLE' } }); return; }
      const body = await jsonBody(request, 1024 * 1024); send(response, 200, await importUsage(options, body)); return;
    }
    if (request.method === 'GET' && url.pathname === '/billing') {
      response.writeHead(200, { 'content-type': 'text/html; charset=utf-8', 'cache-control': 'no-store',
        'x-content-type-options': 'nosniff', 'x-frame-options': 'DENY', 'referrer-policy': 'no-referrer',
        'content-security-policy': "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'self'; frame-ancestors 'none'" });
      response.end(readFileSync(BILLING_PAGE)); return;
    }
    if (request.method === 'GET' && ['/api/billing/balance', '/api/billing/usage', '/api/billing/entries'].includes(url.pathname)) {
      if (!authenticated(request)) { send(response, 403, { ok: false, error: { code: 'PAIRED_REQUIRED' } }); return; }
      if (!billingUiConfigured(options)) { send(response, 503, { ok: false, error: { code: 'BILLING_UI_UNAVAILABLE' } }); return; }
      try {
        if (url.pathname === '/api/billing/balance') send(response, 200, await billingBalance(options, account.actorId));
        else if (url.pathname === '/api/billing/usage') send(response, 200, await billingUsage(options, account.actorId));
        else send(response, 200, await billingEntries(options, account.actorId, Object.fromEntries(url.searchParams)));
      } catch (error) { throw billingError(error); }
      return;
    }
    if (request.method === 'POST' && ['/api/billing/gift-cards/preview', '/api/billing/gift-cards/redeem'].includes(url.pathname)) {
      if (!authenticated(request) || !sameOrigin(request)) { send(response, 403, { ok: false, error: { code: 'PAIRED_SAME_ORIGIN_REQUIRED' } }); return; }
      if (!billingUiConfigured(options)) { send(response, 503, { ok: false, error: { code: 'BILLING_UI_UNAVAILABLE' } }); return; }
      const body = await jsonBody(request, 2048);
      try {
        if (url.pathname === '/api/billing/gift-cards/preview') send(response, 200, await previewGiftCard(options, body.code, account.actorId));
        else send(response, 200, await redeemGiftCard(options, body.code, account.actorId));
      } catch (error) { throw billingError(error); }
      return;
    }
    if (request.method === 'GET' && url.pathname === '/api/health') {
      send(response, 200, {
        ok: true,
        service: 'cindy-preview-ui',
        fallback: true,
        mode: MODE,
        adapter: 'apps/host/src/selfhost-web-groups.mjs',
        base: options.base,
        ...(realState ? {
          projectName: realState.projectName,
          partnerNames: realState.partners.map((partner) => partner.name),
          model: realState.model,
        } : {}),
      });
      return;
    }
    if (request.method === 'GET' && (url.pathname === '/' || url.pathname === '/index.html')) {
      response.writeHead(200, {
        'content-type': 'text/html; charset=utf-8',
        'cache-control': 'no-store',
        'x-content-type-options': 'nosniff',
        'x-frame-options': 'DENY',
        'referrer-policy': 'no-referrer',
        'content-security-policy': "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
      });
      response.end(readFileSync(PAGE));
      return;
    }
    if (request.method === 'GET' && url.pathname === '/favicon.ico') {
      response.writeHead(204);
      response.end();
      return;
    }
    if (request.method === 'POST' && url.pathname === '/api/login') {
      if (!sameOrigin(request)) {
        send(response, 403, { ok: false, error: { code: 'SAME_ORIGIN_REQUIRED' } });
        return;
      }
      prune();
      if (failures.length >= 5) {
        send(response, 429, { ok: false, error: { code: 'TOO_MANY_ATTEMPTS' } }, { 'retry-after': '60' });
        return;
      }
      const body = await jsonBody(request, 2048);
      if (!safeEqual(body.code ?? '', pairingCode)) {
        failures.push(Date.now());
        send(response, 401, { ok: false, error: { code: 'INVALID_PAIRING_CODE' } });
        return;
      }
      const token = randomBytes(32).toString('base64url');
      sessions.set(token, Date.now() + 12 * 60 * 60_000);
      failures.length = 0;
      send(response, 200, { ok: true }, {
        'set-cookie': `cindy_preview_ui=${token}; HttpOnly; SameSite=Strict; Path=/; Max-Age=43200`,
      });
      return;
    }
    if (request.method === 'POST' && url.pathname === '/api/logout') {
      const token = tokenFrom(request);
      if (token) sessions.delete(token);
      send(response, 200, { ok: true }, {
        'set-cookie': 'cindy_preview_ui=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0',
      });
      return;
    }
    if (request.method === 'GET' && url.pathname === '/api/session') {
      if (!authenticated(request)) {
        send(response, 200, { authenticated: false, fallback: true, mode: MODE });
        return;
      }
      send(response, 200, {
        authenticated: true,
        fallback: true,
        mode: MODE,
        account: { name: account.name, actorId: account.actorId },
        adapter: 'apps/host/src/selfhost-web-groups.mjs',
        ...(realState ? {
          real: {
            projectId: realState.projectId,
            projectName: realState.projectName,
            publisherId: realState.publisherId,
            model: realState.model,
            partners: realState.partners.map((partner) => ({
              partnerId: partner.id, partnerName: partner.name,
            })),
          },
        } : {}),
      });
      return;
    }
    if (request.method === 'POST' && ['/api/rpc', '/api/preview/groups', '/api/preview/partners',
      '/api/preview/tasks/claim', '/api/preview/tasks/complete'].includes(url.pathname)) {
      if (!authenticated(request) || !sameOrigin(request)) {
        send(response, 403, { ok: false, error: { code: 'PAIRED_SAME_ORIGIN_REQUIRED' } });
        return;
      }
    }
    if (request.method === 'POST' && url.pathname === '/api/rpc') {
      const body = await jsonBody(request);
      const action = body.action;
      const args = body.args ?? [];
      if (!['groups', 'group', 'send', 'read', 'executionControl', 'planComment'].includes(action)
        || !Array.isArray(args) || args.length > 3) {
        send(response, 400, { ok: false, error: { code: 'UNSUPPORTED_ACTION' } });
        return;
      }
      if (MODE === 'real') {
        let result;
        if (action === 'groups') result = { ok: true, groups: await realGroups() };
        else if (action === 'group') result = { ok: true, group: await realGroup(args[0]) };
        else if (action === 'send') result = await realSend(args[0]);
        else result = { ok: true };
        send(response, 200, result);
        return;
      }
      if (typeof groupAction !== 'function') {
        send(response, 503, { ok: false, error: { code: 'WEB_ADAPTER_UNAVAILABLE' } });
        return;
      }
      send(response, 200, await groupAction(action, args, { id: account.actorId }, apiRequest));
      return;
    }
    if (request.method === 'GET' && url.pathname === '/api/preview/partners') {
      if (!authenticated(request)) {
        send(response, 403, { ok: false, error: { code: 'PAIRED_REQUIRED' } });
        return;
      }
      if (MODE === 'real') {
        send(response, 200, {
          partners: realState.partners.map((partner) => ({
            id: partner.id, name: partner.name,
            kind: 'bot', actorKind: 'bot', realRunner: true, real: true,
          })),
        });
        return;
      }
      const actors = await backend('/v1/actors');
      send(response, 200, {
        partners: (Array.isArray(actors) ? actors : []).filter((a) => a.kind === 'bot'),
      });
      return;
    }
    if (request.method === 'POST' && url.pathname === '/api/preview/partners') {
      const body = await jsonBody(request);
      const name = limitedText(body.name, 100);
      if (MODE === 'real') {
        const result = await addRealPartner(name);
        send(response, 200, {
          ok: true,
          partner: result.partner,
          runnerStarted: !!result.runnerStarted,
          restartRequired: !!result.restartRequired,
          existing: !!result.existing,
          real: true,
        });
        return;
      }
      const actor = await backend('/v1/actors', 'POST', {
        kind: 'bot', name, externalId: 'preview-ui-' + operationId(), operationId: operationId(),
      });
      send(response, 200, { ok: true, partner: actor });
      return;
    }
    if (request.method === 'POST' && url.pathname === '/api/preview/groups') {
      const body = await jsonBody(request);
      const name = limitedText(body.name, 40);
      if (MODE === 'real') {
        const created = await realCreateRoom(name, body.participants);
        send(response, 200, { ok: true, roomId: created.roomId, real: true });
        return;
      }
      const participants = Array.isArray(body.participants) ? body.participants.map(actorId) : [];
      if (participants.length > 6) {
        send(response, 400, { ok: false, error: { code: 'TOO_MANY_PARTICIPANTS' } });
        return;
      }
      const room = await backend('/v1/conversations', 'POST', {
        kind: 'group', name, participants, operationId: operationId(),
      });
      send(response, 200, { ok: true, roomId: room.id });
      return;
    }
    if (request.method === 'GET' && url.pathname === '/api/preview/tasks') {
      if (!authenticated(request)) {
        send(response, 403, { ok: false, error: { code: 'PAIRED_REQUIRED' } });
        return;
      }
      const room = roomId(url.searchParams.get('room'));
      if (MODE === 'real') {
        send(response, 200, { executions: await realTasks(room), real: true });
        return;
      }
      const tasks = await backend(`/v1/conversations/${room}/executions`);
      send(response, 200, { executions: Array.isArray(tasks) ? tasks : [] });
      return;
    }
    if (request.method === 'POST' && url.pathname === '/api/preview/tasks/claim') {
      if (MODE === 'real') {
        send(response, 403, { ok: false, error: { code: 'REAL_MODE_MANUAL_EXECUTION_DISABLED' } });
        return;
      }
      const body = await jsonBody(request);
      const bot = actorId(body.botId);
      const payload = { operationId: operationId(), executorId: 'preview-browser-ui' };
      if (body.executionId !== undefined) payload.executionId = roomId(body.executionId);
      const claimed = await backend('/v1/executions/claim', 'POST', payload, bot);
      send(response, 200, { ok: true, execution: claimed?.execution ?? null });
      return;
    }
    if (request.method === 'POST' && url.pathname === '/api/preview/tasks/complete') {
      if (MODE === 'real') {
        send(response, 403, { ok: false, error: { code: 'REAL_MODE_MANUAL_EXECUTION_DISABLED' } });
        return;
      }
      const body = await jsonBody(request);
      const room = roomId(body.roomId);
      const execution = roomId(body.executionId);
      const bot = actorId(body.botId);
      const text = limitedText(body.text, 8000);
      if (!Number.isSafeInteger(body.epoch) || body.epoch < 1) {
        throw Object.assign(new Error('bad epoch'), { status: 400, code: 'INVALID_EPOCH' });
      }
      await backend(`/v1/conversations/${room}/executions/${execution}`, 'POST', {
        operationId: operationId(), action: 'complete', executorId: 'preview-browser-ui',
        epoch: body.epoch, content: [{ type: 'text', text }],
      }, bot);
      send(response, 200, { ok: true });
      return;
    }
    send(response, 404, { ok: false, error: { code: 'NOT_FOUND' } });
  } catch (error) {
    failRequest(response, error);
  }
});

server.requestTimeout = 180_000;
server.headersTimeout = 10_000;
server.listen(options.port, LOOPBACK, () => {
  process.stdout.write(`cindy preview UI on http://${LOOPBACK}:${options.port} (fallback, Web group adapter)\n`);
});
for (const signal of ['SIGTERM', 'SIGINT']) process.on(signal, () => server.close(() => process.exit(0)));
