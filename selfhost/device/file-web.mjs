#!/usr/bin/env node
/**
 * Authenticated Host/Web adapter for the task-bound read-only device file browser.
 *
 * Security model:
 *   - Every file API requires a browser session created by POST /api/login with
 *     a synthetic operator account token.  The token is verified against the
 *     operator worker configuration; the controller is derived from the session,
 *     never from a request parameter.
 *   - The session controller must own the task context, and the task context
 *     names the target device and task directory.  Guessing or switching
 *     controller/task/target in a query or body is rejected.
 *   - POST requires a same-origin Origin header; the session cookie is HttpOnly
 *     and SameSite=Strict.  Loopback is not treated as authentication.
 *   - File operations remain read-only and use the already verified file-cli /
 *     Device Link / original file-service chain.  No upload, delete, rename,
 *     search, watch or remote command route exists.
 *
 * The `/tasks` page is a minimal Host task-entry bridge (explicitly not the
 * original renderer).  It logs in, lists only tasks owned by the session
 * controller, and opens the task-bound file page.  The original task-ui media,
 * history, attachment and agent-control code is untouched.
 */
import { createServer } from 'node:http';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { readFile, lstat } from 'node:fs/promises';
import { randomUUID, timingSafeEqual } from 'node:crypto';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const execFileAsync = promisify(execFile);
const HERE = path.dirname(fileURLToPath(import.meta.url));
const PAGE_FILE = path.join(HERE, 'file-browser.html');
const HOST_PAGE_FILE = path.join(HERE, 'file-host.html');
const ID = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$/;
const TASK_ID = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/;
const SHA256 = /^[0-9a-f]{64}$/;
const COOKIE = 'aindy_file_session';
const SESSION_TTL_MS = 30 * 60 * 1000;
const LOOPBACK = '127.0.0.1';

class UsageError extends Error {}
class HttpError extends Error {
  constructor(status, code, message, extra = {}) {
    super(message);
    this.status = status;
    this.code = code;
    this.extra = extra;
  }
}
class CliFailure extends Error {
  constructor(payload) {
    super(String(payload?.message ?? payload?.code ?? 'file CLI failed'));
    this.payload = payload;
  }
}

function parseArgs(argv) {
  const options = { configs: [], work: null, port: 0, node: process.execPath, fileCli: null, taskContext: null };
  for (let index = 0; index < argv.length; index++) {
    const arg = argv[index];
    if (!arg.startsWith('--')) throw new UsageError(`unexpected argument ${arg}`);
    const name = arg.slice(2);
    const value = argv[index + 1];
    if (value === undefined || value.startsWith('--')) throw new UsageError(`missing value for --${name}`);
    index++;
    if (name === 'config') {
      const separator = value.indexOf('=');
      if (separator <= 0 || separator === value.length - 1) {
        throw new UsageError('--config must be <controller-id>=<worker-config-path>');
      }
      options.configs.push({ id: value.slice(0, separator), configPath: path.resolve(value.slice(separator + 1)) });
    } else if (name === 'work') {
      options.work = path.resolve(value);
    } else if (name === 'port') {
      if (!/^(?:0|[1-9][0-9]{0,4})$/.test(value) || Number(value) > 65535) throw new UsageError('--port must be 0..65535');
      options.port = Number(value);
    } else if (name === 'node') {
      options.node = path.resolve(value);
    } else if (name === 'file-cli') {
      options.fileCli = path.resolve(value);
    } else if (name === 'task-context') {
      options.taskContext = path.resolve(value);
    } else {
      throw new UsageError(`unknown option --${name}`);
    }
  }
  if (!options.work) throw new UsageError('--work is required');
  if (options.configs.length < 1) throw new UsageError('at least one --config <controller-id>=<path> is required');
  const seen = new Set();
  for (const item of options.configs) {
    if (!ID.test(item.id)) throw new UsageError(`invalid controller id ${item.id}`);
    if (seen.has(item.id)) throw new UsageError(`duplicate controller id ${item.id}`);
    seen.add(item.id);
  }
  return options;
}

async function loadControllers(options) {
  const controllers = new Map();
  for (const item of options.configs) {
    let config;
    try {
      config = JSON.parse(await readFile(item.configPath, 'utf8'));
    } catch (error) {
      throw new UsageError(`cannot read controller ${item.id}: ${error instanceof Error ? error.message : String(error)}`);
    }
    if (config.deviceId !== item.id) throw new UsageError(`controller ${item.id} config has deviceId ${String(config.deviceId)}`);
    const receiveDir = config?.fileService?.receiveDir;
    if (typeof receiveDir !== 'string' || !path.isAbsolute(receiveDir)) {
      throw new UsageError(`controller ${item.id} config has no absolute fileService.receiveDir`);
    }
    let token = config.token;
    if (!token && config.tokenFile) {
      try {
        token = (await readFile(path.resolve(config.tokenFile), 'utf8')).trim();
      } catch (error) {
        throw new UsageError(`cannot read controller ${item.id} token: ${error instanceof Error ? error.message : String(error)}`);
      }
    }
    if (typeof token !== 'string' || token.length < 12) {
      throw new UsageError(`controller ${item.id} config has no usable account token`);
    }
    const stat = await lstat(receiveDir).catch(() => null);
    if (!stat?.isDirectory() || stat.isSymbolicLink()) throw new UsageError(`controller ${item.id} receiveDir is not a plain directory`);
    controllers.set(item.id, {
      id: item.id,
      configPath: item.configPath,
      receiveDir: path.resolve(receiveDir),
      token,
      name: typeof config.deviceName === 'string' ? config.deviceName : item.id,
    });
  }
  return controllers;
}

function normalizeTaskDir(value) {
  if (typeof value !== 'string' || value.length > 4096 || value.includes('\0') || value.includes('\\') || path.isAbsolute(value)) {
    throw new UsageError('task dir must be a relative slash path');
  }
  const parts = value.split('/').filter(Boolean);
  if (parts.some((part) => part === '..' || part === '.')) throw new UsageError('task dir must not contain . or ..');
  return parts.join('/');
}

async function loadTaskContexts(options, controllers) {
  const tasks = new Map();
  if (!options.taskContext) throw new UsageError('--task-context is required for the task-bound entry');
  let raw;
  try {
    raw = JSON.parse(await readFile(options.taskContext, 'utf8'));
  } catch (error) {
    throw new UsageError(`cannot read task context: ${error instanceof Error ? error.message : String(error)}`);
  }
  const list = Array.isArray(raw) ? raw : raw?.tasks;
  if (!Array.isArray(list) || list.length === 0) throw new UsageError('task context must contain a non-empty tasks array');
  for (const item of list) {
    const taskId = String(item?.taskId ?? '');
    const controller = String(item?.controller ?? '');
    const deviceId = String(item?.deviceId ?? '');
    const dir = normalizeTaskDir(item?.dir ?? '');
    if (!TASK_ID.test(taskId)) throw new UsageError(`invalid task id ${taskId}`);
    if (!controllers.has(controller)) throw new UsageError(`task ${taskId} names unknown controller ${controller}`);
    if (!ID.test(deviceId) || deviceId === controller) throw new UsageError(`task ${taskId} names invalid device ${deviceId}`);
    if (tasks.has(taskId)) throw new UsageError(`duplicate task id ${taskId}`);
    tasks.set(taskId, {
      taskId,
      title: typeof item?.title === 'string' && item.title.trim() ? item.title.trim().slice(0, 200) : taskId,
      room: typeof item?.room === 'string' && item.room.trim() ? item.room.trim().slice(0, 128) : null,
      controller,
      deviceId,
      dir,
    });
  }
  return tasks;
}

function parseJsonOutput(text) {
  const trimmed = String(text ?? '').trim();
  if (!trimmed) return null;
  try {
    return JSON.parse(trimmed);
  } catch {
    return null;
  }
}

async function runCli(options, controller, args, timeout) {
  const fileCli = options.fileCli ?? path.join(HERE, 'file-cli.mjs');
  const command = [fileCli, ...args, '--work', options.work, '--controller', controller.id, '--config', controller.configPath, '--json'];
  try {
    const result = await execFileAsync(options.node, command, {
      cwd: options.work,
      timeout,
      maxBuffer: 32 * 1024 * 1024,
      env: { ...process.env, AINDY_NODE: options.node },
    });
    const payload = parseJsonOutput(result.stdout);
    if (!payload) throw new HttpError(502, 'BAD_CLI_OUTPUT', 'operator CLI returned no JSON');
    return payload;
  } catch (error) {
    const payload = parseJsonOutput(error?.stdout);
    if (payload) throw new CliFailure(payload);
    if (error instanceof HttpError) throw error;
    const code = error?.killed ? 'CLI_TIMEOUT' : error?.code === 'ENOENT' ? 'CLI_MISSING' : 'CLI_FAILED';
    throw new HttpError(502, code, `operator CLI failed: ${error instanceof Error ? error.message : String(error)}`);
  }
}

function statusForCode(code) {
  if (code === 'TARGET_NOT_AUTHORIZED' || code === 'CONTROLLER_NOT_AUTHORIZED'
      || code === 'TARGET_REMOTE_DISABLED' || String(code).startsWith('AUTHORIZATION_')) return 403;
  if (code === 'TARGET_OFFLINE' || code === 'DEVICE_OFFLINE' || code === 'FILE_SERVICE_DISABLED'
      || code === 'TRANSFER_ACTIVE' || code === 'TRANSFER_CANCELLED'
      || code === 'METADATA_CHANGED') return 409;
  if (code === 'INTEGRITY_MISMATCH' || code === 'SOURCE_CHANGED'
      || code === 'PARTIAL_INVALID' || code === 'PARTIAL_MISSING') return 422;
  if (code === 'FILE_TOO_LARGE') return 413;
  if (code === 'BAD_REQUEST' || code === 'USAGE' || code === 'BAD_EXPECTED_SHA256'
      || code === 'BAD_TRANSFER_ID' || code === 'TARGET_SELF' || code === 'NOT_A_FILE'
      || code === 'UNSAFE_DESTINATION' || code === 'DESTINATION_IS_SYMLINK'
      || code === 'DESTINATION_IS_DIRECTORY' || code === 'UNSAFE_PLATFORM'
      || code === 'CONTROLLER_INVALID' || code === 'CONTROLLER_NOT_PAIRED') return 400;
  if (code === 'CONTROLLER_NOT_FOUND' || code === 'TASK_NOT_FOUND') return 404;
  if (code === 'RELAY_UNAVAILABLE' || code === 'ACCOUNT_SERVICE_UNAVAILABLE'
      || code === 'RECEIVE_DIR_MISSING' || code === 'RECEIVE_ROOT_CHANGED') return 503;
  return 502;
}

function sendJson(response, status, value, headers = {}) {
  response.writeHead(status, {
    'content-type': 'application/json; charset=utf-8',
    'cache-control': 'no-store',
    'x-content-type-options': 'nosniff',
    'referrer-policy': 'no-referrer',
    ...headers,
  });
  response.end(JSON.stringify(value));
}

function sendHtml(response, html) {
  response.writeHead(200, {
    'content-type': 'text/html; charset=utf-8',
    'cache-control': 'no-store',
    'x-content-type-options': 'nosniff',
    'referrer-policy': 'no-referrer',
    'content-security-policy': "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'self'; frame-ancestors http://127.0.0.1:* http://localhost:*",
  });
  response.end(html);
}

async function readJsonBody(request, limit = 64 * 1024) {
  let size = 0;
  const chunks = [];
  for await (const chunk of request) {
    size += chunk.length;
    if (size > limit) throw new HttpError(413, 'PAYLOAD_TOO_LARGE', 'request body is too large');
    chunks.push(chunk);
  }
  if (!request.headers['content-type']?.startsWith('application/json')) {
    throw new HttpError(415, 'INVALID_CONTENT_TYPE', 'application/json is required');
  }
  try {
    const value = JSON.parse(Buffer.concat(chunks).toString('utf8'));
    if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('object required');
    return value;
  } catch {
    throw new HttpError(400, 'INVALID_JSON', 'request body is not a JSON object');
  }
}

function textField(value, name, { optional = false, max = 4096 } = {}) {
  if (value === undefined || value === null) {
    if (optional) return undefined;
    throw new HttpError(400, 'BAD_REQUEST', `${name} is required`);
  }
  if (typeof value !== 'string' || value.length > max || value.includes('\0')) {
    throw new HttpError(400, 'BAD_REQUEST', `${name} is invalid`);
  }
  return value;
}

function relativePath(value, name, { optional = false } = {}) {
  const rel = textField(value, name, { optional, max: 4096 });
  if (rel === undefined) return undefined;
  if (rel.includes('\\') || path.isAbsolute(rel) || rel.split('/').includes('..')) {
    throw new HttpError(400, 'BAD_REQUEST', `${name} must be a relative path inside the task directory`);
  }
  return rel;
}

function expectedSha(value) {
  if (value === undefined || value === null || value === '') return undefined;
  if (typeof value !== 'string' || !SHA256.test(value)) throw new HttpError(400, 'BAD_EXPECTED_SHA256', 'expectSha256 must be 64 lowercase hex characters');
  return value;
}

function transferId(value) {
  if (value === undefined || value === null || value === '') return undefined;
  if (typeof value !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9_-]{7,63}$/.test(value)) {
    throw new HttpError(400, 'BAD_TRANSFER_ID', 'transferId must be 8..64 letters, digits, _ or -');
  }
  return value;
}

async function localReceivedPath(controller, dest) {
  const rel = relativePath(dest, 'dest');
  if (!rel) throw new HttpError(400, 'BAD_REQUEST', 'dest is required');
  const resolved = path.resolve(controller.receiveDir, rel);
  if (resolved === controller.receiveDir || !resolved.startsWith(controller.receiveDir + path.sep)) {
    throw new HttpError(400, 'BAD_REQUEST', 'dest must stay inside the operator receiveDir');
  }
  const info = await lstat(resolved).catch(() => null);
  if (!info?.isFile() || info.isSymbolicLink()) throw new HttpError(400, 'BAD_REQUEST', 'dest is not a regular received file');
  return resolved;
}

function failurePayload(error) {
  if (error instanceof CliFailure) {
    const payload = error.payload && typeof error.payload === 'object' ? error.payload : {};
    const code = typeof payload.code === 'string' ? payload.code : 'OPERATION_FAILED';
    return { status: statusForCode(code), body: { ...payload, ok: false, code } };
  }
  if (error instanceof HttpError) return { status: error.status, body: { ok: false, code: error.code, message: error.message, ...error.extra } };
  return { status: 500, body: { ok: false, code: 'ADAPTER_ERROR', message: error instanceof Error ? error.message : String(error) } };
}

function originAllowed(request, port) {
  const origin = request.headers.origin;
  if (!origin) return false;
  return origin === `http://${LOOPBACK}:${port}` || origin === `http://localhost:${port}`;
}

function cookieValue(request, name) {
  const header = request.headers.cookie;
  if (!header) return null;
  for (const part of header.split(';')) {
    const separator = part.indexOf('=');
    if (separator < 0) continue;
    if (part.slice(0, separator).trim() === name) return decodeURIComponent(part.slice(separator + 1).trim());
  }
  return null;
}

function sessionCookie(value) {
  return `${COOKIE}=${encodeURIComponent(value)}; HttpOnly; SameSite=Strict; Path=/; Max-Age=${Math.floor(SESSION_TTL_MS / 1000)}`;
}

function requireSession(request, sessions) {
  const sid = cookieValue(request, COOKIE);
  const session = sid ? sessions.get(sid) : null;
  if (!session || session.expires <= Date.now()) {
    if (sid) sessions.delete(sid);
    throw new HttpError(401, 'AUTHENTICATION_REQUIRED', 'log in through /tasks first');
  }
  session.expires = Date.now() + SESSION_TTL_MS;
  return { sid, session };
}

function taskValue(value, tasks) {
  const taskId = textField(value, 'task', { max: 128 });
  if (!TASK_ID.test(taskId)) throw new HttpError(400, 'BAD_REQUEST', 'task is invalid');
  const task = tasks.get(taskId);
  if (!task) throw new HttpError(404, 'TASK_NOT_FOUND', 'task context not found');
  return task;
}

function withinTaskDir(task, relPath) {
  if (!task.dir) return true;
  const normalized = String(relPath ?? '').replace(/\/+$/, '');
  return normalized === task.dir || normalized.startsWith(`${task.dir}/`);
}

function taskForSession(session, value, tasks) {
  if (value === undefined || value === null || value === '') throw new HttpError(400, 'TASK_REQUIRED', 'task context is required');
  const task = taskValue(value, tasks);
  if (task.controller !== session.controller) {
    throw new HttpError(403, 'TASK_CONTEXT_MISMATCH', 'task is owned by another operator identity');
  }
  return task;
}

function assertNoSwitch(url, body = null) {
  if (url.searchParams.has('controller') || url.searchParams.has('to')) {
    throw new HttpError(403, 'TASK_CONTEXT_MISMATCH', 'controller/target are derived from the session and task context');
  }
  if (body && (Object.hasOwn(body, 'controller') || Object.hasOwn(body, 'to'))) {
    throw new HttpError(403, 'TASK_CONTEXT_MISMATCH', 'controller/target are derived from the session and task context');
  }
}

function controllerForToken(token, controllers) {
  const bytes = Buffer.from(String(token));
  for (const controller of controllers.values()) {
    const expected = Buffer.from(controller.token);
    if (bytes.length === expected.length && timingSafeEqual(bytes, expected)) return controller;
  }
  return null;
}

function publicTask(task) {
  return { taskId: task.taskId, title: task.title, room: task.room, controller: task.controller, deviceId: task.deviceId, dir: task.dir };
}

async function main() {
  const options = parseArgs(process.argv.slice(2));
  const controllers = await loadControllers(options);
  const tasks = await loadTaskContexts(options, controllers);
  const page = await readFile(PAGE_FILE, 'utf8');
  const hostPage = await readFile(HOST_PAGE_FILE, 'utf8');
  const sessions = new Map();
  const locks = new Map();
  function withControllerLock(id, operation) {
    const previous = locks.get(id) ?? Promise.resolve();
    const run = previous.then(operation, operation);
    locks.set(id, run.catch(() => undefined));
    return run;
  }

  async function taskTarget(task) {
    const payload = await withControllerLock(task.controller, () => runCli(options, controllers.get(task.controller), ['targets'], 60_000));
    const row = (Array.isArray(payload.targets) ? payload.targets : []).find((item) => item.deviceId === task.deviceId);
    if (!row || row.authorization !== 'active') {
      throw new HttpError(403, 'TARGET_NOT_AUTHORIZED', 'task target is not authorized for this account', {
        authorization: row?.authorization ?? 'unknown',
        guidance: row?.guidance ?? 'complete pairing and account approval for the bound device',
      });
    }
    if (!row.online) {
      throw new HttpError(409, 'TARGET_OFFLINE', 'task target is approved but currently offline', {
        authorization: row.authorization,
        guidance: row.guidance ?? 'start the bound target worker and retry',
      });
    }
    return { payload, row };
  }

  const server = createServer(async (request, response) => {
    const url = new URL(request.url ?? '/', `http://${LOOPBACK}`);
    try {
      if (request.method === 'POST' && !originAllowed(request, server.address()?.port ?? options.port)) {
        throw new HttpError(403, 'ORIGIN_REJECTED', 'same-origin request is required');
      }
      if (request.method === 'GET' && (url.pathname === '/' || url.pathname === '/tasks')) {
        sendHtml(response, url.pathname === '/tasks' ? hostPage : page);
        return;
      }
      if (request.method === 'GET' && url.pathname === '/api/health') {
        sendJson(response, 200, {
          ok: true, adapter: 'aindy-device-file-web', version: 3,
          loopbackOnly: true, readOnly: true, authenticationRequired: true,
          originalEntry: false, entryLabel: 'Host 任务入口（最小桥接；非原版 renderer）',
        });
        return;
      }
      if (request.method === 'POST' && url.pathname === '/api/login') {
        const body = await readJsonBody(request);
        const token = textField(body.token, 'token', { max: 4096 });
        const controller = controllerForToken(token, controllers);
        if (!controller) throw new HttpError(401, 'LOGIN_REJECTED', 'synthetic account token was rejected');
        const sid = randomUUID();
        sessions.set(sid, { controller: controller.id, name: controller.name, expires: Date.now() + SESSION_TTL_MS });
        sendJson(response, 200, {
          ok: true, controller: controller.id, name: controller.name,
          tasks: [...tasks.values()].filter((task) => task.controller === controller.id).map(publicTask),
        }, { 'set-cookie': sessionCookie(sid) });
        return;
      }
      if (request.method === 'POST' && url.pathname === '/api/logout') {
        const { sid } = requireSession(request, sessions);
        sessions.delete(sid);
        sendJson(response, 200, { ok: true }, { 'set-cookie': `${COOKIE}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0` });
        return;
      }
      if (request.method === 'GET' && url.pathname === '/api/session') {
        const { session } = requireSession(request, sessions);
        sendJson(response, 200, {
          ok: true, controller: session.controller, name: session.name,
          tasks: [...tasks.values()].filter((task) => task.controller === session.controller).map(publicTask),
        });
        return;
      }
      if (request.method === 'GET' && url.pathname === '/api/tasks') {
        const { session } = requireSession(request, sessions);
        sendJson(response, 200, {
          ok: true, controller: session.controller,
          tasks: [...tasks.values()].filter((task) => task.controller === session.controller).map(publicTask),
        });
        return;
      }
      if (request.method === 'GET' && url.pathname === '/api/task') {
        const { session } = requireSession(request, sessions);
        assertNoSwitch(url);
        const task = taskForSession(session, url.searchParams.get('task'), tasks);
        const { row } = await taskTarget(task);
        sendJson(response, 200, {
          ok: true, controller: session.controller, task, target: row,
          entry: { id: 'aindy-device-file-web', original: false, label: '独立只读入口（非原版 Web）' },
        });
        return;
      }
      if (url.pathname.startsWith('/api/')) {
        const { session } = requireSession(request, sessions);
        const controller = controllers.get(session.controller);
        if (request.method === 'GET' && url.pathname === '/api/targets') {
          assertNoSwitch(url);
          const task = taskForSession(session, url.searchParams.get('task'), tasks);
          const { payload, row } = await taskTarget(task);
          sendJson(response, 200, {
            ...payload, controller: session.controller, authorizationSource: 'session-task-context',
            relayFallback: false, targets: [row], task, target: row,
          });
          return;
        }
        if (request.method === 'GET' && url.pathname === '/api/list') {
          assertNoSwitch(url);
          const task = taskForSession(session, url.searchParams.get('task'), tasks);
          const rel = relativePath(url.searchParams.get('path') ?? task.dir, 'path', { optional: true }) ?? task.dir;
          if (!withinTaskDir(task, rel)) throw new HttpError(403, 'TASK_CONTEXT_MISMATCH', 'path is outside the bound task directory');
          await taskTarget(task);
          const payload = await withControllerLock(session.controller, () => runCli(options, controller, ['list', '--to', task.deviceId, '--path', rel], 60_000));
          sendJson(response, 200, { ...payload, controller: session.controller, sourceDevice: task.deviceId, targetOwnership: 'task-bound-device-directory', task });
          return;
        }
        if (request.method === 'GET' && url.pathname === '/api/preview') {
          assertNoSwitch(url);
          const task = taskForSession(session, url.searchParams.get('task'), tasks);
          const rel = relativePath(url.searchParams.get('path'), 'path');
          if (!withinTaskDir(task, rel)) throw new HttpError(403, 'TASK_CONTEXT_MISMATCH', 'path is outside the bound task directory');
          await taskTarget(task);
          const payload = await withControllerLock(session.controller, () => runCli(options, controller, ['preview', '--to', task.deviceId, '--path', rel], 60_000));
          sendJson(response, 200, { ...payload, controller: session.controller, sourceDevice: task.deviceId, targetOwnership: 'task-bound-device-directory', task });
          return;
        }
        if (request.method === 'GET' && url.pathname === '/api/info') {
          assertNoSwitch(url);
          const task = taskForSession(session, url.searchParams.get('task'), tasks);
          await taskTarget(task);
          const payload = await withControllerLock(session.controller, () => runCli(options, controller, ['info', '--to', task.deviceId], 60_000));
          sendJson(response, 200, { ...payload, controller: session.controller, sourceDevice: task.deviceId, targetOwnership: 'task-bound-device-directory', task });
          return;
        }
        if (request.method === 'GET' && url.pathname === '/api/transfers') {
          assertNoSwitch(url);
          const task = taskForSession(session, url.searchParams.get('task'), tasks);
          const payload = await withControllerLock(session.controller, () => runCli(options, controller, ['transfers'], 60_000));
          sendJson(response, 200, { ...payload, task });
          return;
        }
        if (request.method === 'POST' && url.pathname === '/api/download') {
          const body = await readJsonBody(request);
          assertNoSwitch(url, body);
          const task = taskForSession(session, body.task, tasks);
          const rel = relativePath(body.path, 'path');
          if (!withinTaskDir(task, rel)) throw new HttpError(403, 'TASK_CONTEXT_MISMATCH', 'path is outside the bound task directory');
          await taskTarget(task);
          const dest = relativePath(body.dest, 'dest', { optional: true });
          const expect = expectedSha(body.expectSha256);
          const transfer = transferId(body.transferId);
          const args = ['download', '--to', task.deviceId, '--path', rel];
          if (dest !== undefined) args.push('--dest', dest);
          if (expect !== undefined) args.push('--expect-sha256', expect);
          if (transfer !== undefined) args.push('--transfer-id', transfer);
          const payload = await withControllerLock(session.controller, () => runCli(options, controller, args, 300_000));
          sendJson(response, 200, { ...payload, task });
          return;
        }
        if (request.method === 'POST' && url.pathname === '/api/verify') {
          const body = await readJsonBody(request);
          assertNoSwitch(url, body);
          const task = taskForSession(session, body.task, tasks);
          const local = await localReceivedPath(controller, body.dest);
          const expect = expectedSha(body.expectSha256);
          const args = ['verify', '--path', local];
          if (expect !== undefined) args.push('--expect-sha256', expect);
          const payload = await withControllerLock(session.controller, () => runCli(options, controller, args, 60_000));
          sendJson(response, 200, { ...payload, controller: session.controller, dest: body.dest, task });
          return;
        }
        if (request.method === 'POST' && url.pathname === '/api/cancel') {
          const body = await readJsonBody(request);
          assertNoSwitch(url, body);
          const task = taskForSession(session, body.task, tasks);
          const transfer = transferId(body.transferId);
          if (!transfer) throw new HttpError(400, 'BAD_TRANSFER_ID', 'transferId is required');
          const payload = await withControllerLock(session.controller, () => runCli(options, controller, ['cancel', '--transfer-id', transfer], 60_000));
          sendJson(response, 200, { ...payload, task });
          return;
        }
      }
      throw new HttpError(404, 'NOT_FOUND', 'route not found');
    } catch (error) {
      const failure = failurePayload(error);
      if (failure.status >= 500) process.stderr.write(`file-web request failed: ${failure.body.code} ${request.method} ${url.pathname}\n`);
      sendJson(response, failure.status, failure.body);
    }
  });
  server.on('clientError', (_error, socket) => {
    if (socket.writable) socket.end('HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n');
  });
  await new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen({ host: LOOPBACK, port: options.port, exclusive: true }, resolve);
  });
  const address = server.address();
  const port = typeof address === 'object' && address ? address.port : options.port;
  const shutdown = () => {
    server.close(() => process.exit(0));
    setTimeout(() => process.exit(0), 2000).unref();
  };
  process.on('SIGTERM', shutdown);
  process.on('SIGINT', shutdown);
  process.stdout.write(JSON.stringify({
    ok: true, adapter: 'aindy-device-file-web', url: `http://${LOOPBACK}:${port}`, port,
    controllers: [...controllers.keys()], tasks: [...tasks.keys()], loopbackOnly: true, readOnly: true,
    authenticationRequired: true, originalEntry: false,
  }) + '\n');
}

main().catch((error) => {
  process.stderr.write(`file-web: ${error instanceof Error ? error.message : String(error)}\n`);
  process.exitCode = 1;
});
