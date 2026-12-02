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
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import { groupAction } from '../../apps/host/src/selfhost-web-groups.mjs';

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
  };
} catch (error) {
  fail(error.message);
}
if (!Number.isInteger(options.port) || options.port < 1 || options.port > 65535) fail('invalid --port');
if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(options.base)) fail('--base must be a loopback http origin');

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

const server = createServer(async (request, response) => {
  try {
    if (!['127.0.0.1', 'localhost', '[::1]'].includes(new URL(`http://${request.headers.host}`).hostname)) {
      send(response, 403, { ok: false, error: { code: 'LOOPBACK_REQUIRED' } });
      return;
    }
    const url = new URL(request.url ?? '/', `http://${LOOPBACK}:${options.port}`);
    if (request.method === 'GET' && url.pathname === '/api/health') {
      send(response, 200, {
        ok: true,
        service: 'cindy-preview-ui',
        fallback: true,
        adapter: 'apps/host/src/selfhost-web-groups.mjs',
        base: options.base,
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
        send(response, 200, { authenticated: false, fallback: true });
        return;
      }
      send(response, 200, {
        authenticated: true,
        fallback: true,
        account: { name: account.name, actorId: account.actorId },
        adapter: 'apps/host/src/selfhost-web-groups.mjs',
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
      if (!['groups', 'group', 'send', 'read'].includes(action) || !Array.isArray(args) || args.length > 3) {
        send(response, 400, { ok: false, error: { code: 'UNSUPPORTED_ACTION' } });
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
      const actors = await backend('/v1/actors');
      send(response, 200, {
        partners: (Array.isArray(actors) ? actors : []).filter((a) => a.kind === 'bot'),
      });
      return;
    }
    if (request.method === 'POST' && url.pathname === '/api/preview/partners') {
      const body = await jsonBody(request);
      const name = limitedText(body.name, 100);
      const actor = await backend('/v1/actors', 'POST', {
        kind: 'bot', name, externalId: 'preview-ui-' + operationId(), operationId: operationId(),
      });
      send(response, 200, { ok: true, partner: actor });
      return;
    }
    if (request.method === 'POST' && url.pathname === '/api/preview/groups') {
      const body = await jsonBody(request);
      const name = limitedText(body.name, 40);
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
      const tasks = await backend(`/v1/conversations/${room}/executions`);
      send(response, 200, { executions: Array.isArray(tasks) ? tasks : [] });
      return;
    }
    if (request.method === 'POST' && url.pathname === '/api/preview/tasks/claim') {
      const body = await jsonBody(request);
      const bot = actorId(body.botId);
      const payload = { operationId: operationId(), executorId: 'preview-browser-ui' };
      if (body.executionId !== undefined) payload.executionId = roomId(body.executionId);
      const claimed = await backend('/v1/executions/claim', 'POST', payload, bot);
      send(response, 200, { ok: true, execution: claimed?.execution ?? null });
      return;
    }
    if (request.method === 'POST' && url.pathname === '/api/preview/tasks/complete') {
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

server.requestTimeout = 15_000;
server.headersTimeout = 10_000;
server.listen(options.port, LOOPBACK, () => {
  process.stdout.write(`cindy preview UI on http://${LOOPBACK}:${options.port} (fallback, Web group adapter)\n`);
});
for (const signal of ['SIGTERM', 'SIGINT']) process.on(signal, () => server.close(() => process.exit(0)));
