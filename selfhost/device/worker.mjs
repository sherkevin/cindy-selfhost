/**
 * One logical device worker for the Aindy self-hosted device preview.
 *
 * A worker owns exactly one device identity, joins the account's Device Link relay
 * and Agent-Net network through the gateway, stores its credential material in a
 * private state file, and then keeps both upstream connections open.  It is a plain
 * process with a JSON-lines control channel on stdin/stdout so a supervisor can run
 * two or more workers on one loopback relay and observe delivery:
 *
 *   node worker.mjs --config worker.json
 *
 * stdout events: registered, pending, ready, received, agent-received, sent,
 * relay-error, closed, reconnecting, revoked, error, stopped.
 * stdin commands: {"type":"send","to":"deviceId","text":"...","id":"..."},
 *                 {"type":"send-agent", ...}, {"type":"status"}, {"type":"stop"}.
 *
 * Restarting the process with the same state directory reuses the approved device
 * credential and reconnects; it does not create a new device.  A relay close of 4410
 * (device removed) stops the worker instead of reconnecting.
 */
import { createHash, randomBytes, randomUUID } from 'node:crypto';
import { mkdir, readFile, rename, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { createInterface } from 'node:readline';
import WebSocket from 'ws';
import {
  AgentNetClient,
  createJoinRequest,
  decryptMedia,
  encryptMedia,
} from '@cindy/agent-net-relay/client';
import { identityFromSeed } from '@cindy/agent-net-relay';
import { nodeRelayAuthCrypto } from '@cindy/device-link/node-relay-crypto';
import {
  computeRelayPairProof,
  createRelaySigningKey,
  verifyRelayDeviceCert,
} from '@cindy/device-link/relay-auth';
import {
  FS_CHANNEL,
  FileServiceError,
  ScopedFileService,
  controllerFileConfig,
  transferRemote,
} from './file-service.mjs';

const CRYPTO = nodeRelayAuthCrypto;
const DEFAULT_JOIN_TIMEOUT_MS = 300_000;
const RECONNECT_DELAYS_MS = [300, 600, 1_200, 2_500, 5_000];
const HEARTBEAT_MS = 20_000;
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function parseArgs(argv) {
  const args = {};
  for (let i = 0; i < argv.length; i++) {
    if (!argv[i].startsWith('--')) continue;
    args[argv[i].slice(2)] = argv[i + 1];
    i++;
  }
  return args;
}

function emit(type, fields = {}) {
  process.stdout.write(JSON.stringify({ type, ...fields }) + '\n');
}

function fatal(code, message, exitCode = 1) {
  emit('error', { code, message });
  process.exit(exitCode);
}

const configPath = parseArgs(process.argv.slice(2)).config;
if (!configPath) fatal('CONFIG_REQUIRED', 'usage: worker.mjs --config <worker.json>', 2);
let config;
try {
  config = JSON.parse(await readFile(path.resolve(configPath), 'utf8'));
} catch (error) {
  fatal('CONFIG_INVALID', error instanceof Error ? error.message : 'invalid config', 2);
}
if (!config.gatewayUrl || (!config.token && !config.tokenFile) || !config.deviceId || !config.stateDir) {
  fatal('CONFIG_INVALID', 'gatewayUrl, token/tokenFile, deviceId and stateDir are required', 2);
}
const gatewayUrl = config.gatewayUrl.replace(/\/+$/, '');
const deviceId = config.deviceId;
const deviceName = config.deviceName || deviceId;
const platform = config.platform || process.platform;
const stateDir = path.resolve(config.stateDir);
const stateFile = path.join(stateDir, 'worker-state.json');
const reconnect = config.reconnect !== false;
const joinTimeoutMs = Number(config.joinTimeoutMs) || DEFAULT_JOIN_TIMEOUT_MS;
let tokenPromise;

async function token() {
  if (config.token) return config.token;
  tokenPromise ??= readFile(path.resolve(config.tokenFile), 'utf8').then((text) => text.trim());
  return tokenPromise;
}

async function request(url, { method = 'GET', body, headers = {}, timeout = 15_000 } = {}) {
  const response = await fetch(url, {
    method,
    headers: {
      ...(body === undefined ? {} : { 'content-type': 'application/json' }),
      ...headers,
    },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    signal: AbortSignal.timeout(timeout),
  });
  const parsed = await response.json().catch(() => null);
  return { status: response.status, ok: response.ok, body: parsed };
}

async function gateway(pathname, options = {}) {
  return request(`${gatewayUrl}${pathname}`, {
    ...options,
    headers: { authorization: `Bearer ${await token()}`, ...(options.headers ?? {}) },
  });
}

async function gatewayOk(pathname, options) {
  const result = await gateway(pathname, options);
  if (!result.ok) throw new Error(`${pathname}: ${result.status} ${result.body?.error?.code ?? ''}`);
  return result.body;
}

async function loadState() {
  try {
    const state = JSON.parse(await readFile(stateFile, 'utf8'));
    if (state.v !== 1 || state.deviceId !== deviceId) return null;
    return state;
  } catch (error) {
    if (error?.code === 'ENOENT') return null;
    throw error;
  }
}

async function saveState(state) {
  await mkdir(stateDir, { recursive: true, mode: 0o700 });
  const tmp = `${stateFile}.${randomUUID()}.tmp`;
  await writeFile(tmp, JSON.stringify(state, null, 2), { mode: 0o600, flag: 'w' });
  await rename(tmp, stateFile);
}

async function register(extra = {}) {
  return gatewayOk('/v1/device/register', {
    method: 'POST',
    body: {
      deviceId,
      deviceName,
      platform,
      appVersion: 'aindy-device-worker',
      ...extra,
    },
  });
}

async function pollDeviceLink(baseUrl, requestId, pollToken) {
  while (true) {
    const result = await request(
      `${baseUrl}/api/device-link/relay/pair/${encodeURIComponent(requestId)}?wait=10`,
      { headers: { 'x-cindy-relay-poll-token': pollToken }, timeout: 20_000 },
    );
    if (!result.ok) throw new Error(`device-link poll: ${result.status} ${result.body?.error?.code ?? ''}`);
    if (result.body?.status === 'approved') return result.body;
    if (result.body?.status === 'rejected') throw new Error('DEVICE_LINK_REQUEST_REJECTED');
    if (result.body?.status === 'expired') throw new Error('DEVICE_LINK_REQUEST_EXPIRED');
  }
}

async function pollAgentNet(baseUrl, networkId, requestId, pollToken) {
  while (true) {
    const result = await request(`${baseUrl}/api/agent-net/join/status`, {
      method: 'POST',
      body: { networkId, requestId, pollToken },
    });
    if (!result.ok) throw new Error(`agent-net poll: ${result.status} ${result.body?.error?.code ?? ''}`);
    if (result.body?.status === 'approved') return result.body;
    if (result.body?.status === 'rejected') throw new Error('AGENT_NET_REQUEST_REJECTED');
    await sleep(250);
  }
}

async function joinAndSave(registration) {
  if (!registration.relay?.joinCode || !registration.agentNet?.joinCode) {
    throw new Error('JOIN_MATERIAL_MISSING');
  }
  const key = createRelaySigningKey(CRYPTO);
  const proof = computeRelayPairProof(CRYPTO, registration.relay.pairSecret, {
    relayId: registration.relay.relayId,
    deviceId,
    publicKey: key.publicKey,
  });
  const pair = await request(`${registration.relay.baseUrl}/api/device-link/relay/pair`, {
    method: 'POST',
    body: {
      code: registration.relay.joinCode,
      deviceId,
      deviceName,
      platform,
      appVersion: 'aindy-device-worker',
      accountUserId: registration.account.actorId,
      publicKey: key.publicKey,
      proof,
    },
  });
  if (!pair.ok) throw new Error(`device-link pair: ${pair.status} ${pair.body?.error?.code ?? ''}`);

  const identitySeed = randomBytes(32).toString('base64url');
  const agentIdentity = identityFromSeed('aindy/device/agent-net-worker', identitySeed, deviceId);
  const agentRequest = createJoinRequest(
    agentIdentity,
    registration.agentNet.networkId,
    registration.agentNet.joinCode,
    deviceName,
    registration.agentNet.pairingSecret,
  );
  const agentJoin = await request(`${registration.agentNet.baseUrl}/api/agent-net/join`, {
    method: 'POST',
    body: agentRequest,
  });
  if (!agentJoin.ok) throw new Error(`agent-net join: ${agentJoin.status} ${agentJoin.body?.error?.code ?? ''}`);

  emit('pending', {
    deviceId,
    relay: { baseUrl: registration.relay.baseUrl, requestId: pair.body.requestId },
    agentNet: {
      baseUrl: registration.agentNet.baseUrl,
      networkId: registration.agentNet.networkId,
      requestId: agentJoin.body.requestId,
    },
  });

  const [relayApproved, agentApproved] = await Promise.all([
    pollDeviceLink(registration.relay.baseUrl, pair.body.requestId, pair.body.pollToken),
    pollAgentNet(registration.agentNet.baseUrl, registration.agentNet.networkId, agentJoin.body.requestId, agentJoin.body.pollToken),
  ]);
  const cert = verifyRelayDeviceCert(
    CRYPTO,
    registration.relay.ownerPublicKey,
    registration.relay.relayId,
    relayApproved.cert,
  );
  if (!cert || cert.deviceId !== deviceId) throw new Error('DEVICE_LINK_CERT_INVALID');
  const state = {
    v: 1,
    deviceId,
    savedAt: new Date().toISOString(),
    relay: {
      baseUrl: registration.relay.baseUrl,
      relayId: registration.relay.relayId,
      ownerPublicKey: registration.relay.ownerPublicKey,
      credential: relayApproved.credential,
      cert,
      keySeed: key.seed,
      publicKey: key.publicKey,
    },
    agentNet: {
      baseUrl: registration.agentNet.baseUrl,
      networkId: registration.agentNet.networkId,
      rootPublicKey: registration.agentNet.rootPublicKey,
      certificate: agentApproved.certificate,
      identitySeed,
      deviceId,
    },
  };
  await saveState(state);
  return state;
}

let stopping = false;
let relaySocket = null;
let agentUplink = null;
let heartbeat = null;
let reconnectAttempts = 0;
let agentReconnectAttempts = 0;
let state = null;
let agentIdentity = null;
let fileService = null;
let controllerFiles = null;
const fsPending = new Map();

function stop(code = 0) {
  stopping = true;
  if (heartbeat) clearInterval(heartbeat);
  heartbeat = null;
  try {
    relaySocket?.close();
  } catch {
    // already closed
  }
  try {
    agentUplink?.close();
  } catch {
    // already closed
  }
  for (const [, entry] of fsPending) {
    clearTimeout(entry.timer);
    entry.reject(new FileServiceError('CHANNEL_CLOSED', 'worker stopped'));
  }
  fsPending.clear();
  void fileService?.close().catch(() => undefined);
  const line = JSON.stringify({ type: 'stopped', deviceId, code }) + '\n';
  process.stdout.write(line, () => process.exit(code));
  setTimeout(() => process.exit(code), 500).unref();
}

function agentClientFor(snapshot, identity) {
  return new AgentNetClient(
    snapshot.agentNet.baseUrl,
    identity,
    snapshot.agentNet.certificate,
    snapshot.agentNet.rootPublicKey,
  );
}

function connectRelay(snapshot) {
  return new Promise((resolve) => {
    const socket = new WebSocket(`${snapshot.relay.baseUrl.replace(/^http/, 'ws')}/api/device-link/ws`, {
      headers: { authorization: `CindyRelay ${snapshot.relay.credential}` },
    });
    relaySocket = socket;
    let settled = false;
    const finish = (ok) => {
      if (!settled) {
        settled = true;
        resolve(ok);
      }
    };
    socket.on('open', () => {
      socket.send(JSON.stringify({
        v: 1,
        kind: 'hello',
        payload: {
          deviceName,
          platform,
          appVersion: 'aindy-device-worker',
          remoteControlEnabled: config.remoteControlEnabled !== false,
          busy: false,
        },
      }));
    });
    socket.on('message', (data) => {
      let message;
      try {
        message = JSON.parse(data.toString());
      } catch {
        return;
      }
      if (message.kind === 'hello-ack') {
        reconnectAttempts = 0;
        emit('ready', {
          deviceId,
          channel: 'device-link',
          userId: message.payload?.userId,
          online: true,
        });
        finish(true);
        return;
      }
      if (message.kind === 'relay-error') {
        const pending = fsPending.get(message.id);
        if (pending) {
          fsPending.delete(message.id);
          clearTimeout(pending.timer);
          pending.reject(new FileServiceError(message.payload?.code ?? 'OPERATION_FAILED', 'relay rejected the file request'));
        }
        emit('relay-error', { code: message.payload?.code, dst: message.payload?.dst ?? message.dst, id: message.id });
        return;
      }
      if (message.kind === 'invoke') {
        void handleFsInvoke(message);
        return;
      }
      if (message.kind === 'invoke-result') {
        const pending = fsPending.get(message.id);
        if (pending) {
          fsPending.delete(message.id);
          clearTimeout(pending.timer);
          const payload = message.payload ?? {};
          if (payload.ok) pending.resolve(payload.result);
          else pending.reject(new FileServiceError(payload.error?.code ?? 'OPERATION_FAILED', payload.error?.message ?? 'file request failed'));
        }
        return;
      }
      if (message.kind === 'push') {
        const payload = message.payload ?? {};
        emit('received', {
          channel: 'device-link',
          from: message.src,
          id: message.id,
          text: typeof payload.text === 'string' ? payload.text : null,
          payload,
        });
      }
    });
    socket.on('close', (code, reason) => {
      if (heartbeat) clearInterval(heartbeat);
      heartbeat = null;
      emit('closed', { channel: 'device-link', code, reason: reason.toString() });
      finish(false);
      if (stopping) return;
      if (code === 4410) {
        emit('revoked', { channel: 'device-link', code });
        stop(0);
        return;
      }
      if (!reconnect) return;
      const delay = RECONNECT_DELAYS_MS[Math.min(reconnectAttempts++, RECONNECT_DELAYS_MS.length - 1)];
      emit('reconnecting', { channel: 'device-link', inMs: delay, attempt: reconnectAttempts });
      setTimeout(() => {
        if (!stopping) connectRelay(snapshot);
      }, delay).unref();
    });
    socket.on('error', (error) => {
      emit('closed', { channel: 'device-link', code: 0, reason: error.message });
      finish(false);
    });
    if (heartbeat) clearInterval(heartbeat);
    heartbeat = setInterval(() => {
      if (socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ v: 1, kind: 'ping' }));
    }, HEARTBEAT_MS);
  });
}

async function handleFsInvoke(message) {
  const payload = message.payload;
  if (!payload || typeof payload !== 'object' || payload.channel !== FS_CHANNEL) return;
  const reply = (body) => {
    if (!relaySocket || relaySocket.readyState !== WebSocket.OPEN) return;
    relaySocket.send(JSON.stringify({
      v: 1,
      kind: 'invoke-result',
      id: message.id,
      dst: message.src,
      payload: body,
    }));
  };
  if (!fileService) {
    reply({ ok: false, error: { code: 'FILE_SERVICE_DISABLED', message: 'this worker exposes no file service' } });
    return;
  }
  try {
    const result = await fileService.handle(payload.op, payload);
    reply({ ok: true, result });
  } catch (error) {
    reply({
      ok: false,
      error: {
        code: error instanceof FileServiceError ? error.code : 'OPERATION_FAILED',
        message: error instanceof Error ? error.message : String(error),
      },
    });
  }
}

function fsInvoke(to, op, params, timeout = 20_000) {
  if (!relaySocket || relaySocket.readyState !== WebSocket.OPEN) {
    return Promise.reject(new FileServiceError('NOT_CONNECTED', 'device link is not connected'));
  }
  const id = `fs-${randomUUID()}`;
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      fsPending.delete(id);
      reject(new FileServiceError('TIMEOUT', `file request ${op} timed out`));
    }, timeout);
    timer.unref?.();
    fsPending.set(id, { resolve, reject, timer });
    relaySocket.send(JSON.stringify({
      v: 1,
      kind: 'invoke',
      id,
      dst: to,
      payload: { channel: FS_CHANNEL, ...params, op },
    }));
  });
}

async function runFsCommand(command, id) {
  if (!controllerFiles) throw new FileServiceError('FILE_SERVICE_DISABLED', 'fileService is not configured');
  if (command.type === 'fs-list') {
    const result = await fsInvoke(command.to, 'list', { path: command.path ?? '' });
    emit('fs-list-result', { id, to: command.to, path: command.path ?? '', entries: result.entries });
    return;
  }
  if (command.type === 'fs-preview') {
    const result = await fsInvoke(command.to, 'preview', { path: command.path });
    const localSha = createHash('sha256').update(Buffer.from(result.content, 'utf8')).digest('hex');
    if (localSha !== result.sha256) throw new FileServiceError('INTEGRITY_MISMATCH', 'preview content hash mismatch');
    emit('fs-preview-result', {
      id,
      to: command.to,
      path: command.path,
      content: result.content,
      size: result.size,
      mtimeMs: result.mtimeMs,
      truncated: result.truncated,
      sha256: localSha,
      verified: true,
    });
    return;
  }
  if (command.type === 'fs-transfer') {
    const result = await transferRemote(
      (payload) => fsInvoke(command.to, payload.op, payload),
      controllerFiles,
      command.path,
      command.dest,
    );
    emit('fs-transfer-result', {
      id,
      to: command.to,
      path: command.path,
      size: result.size,
      mtimeMs: result.mtimeMs,
      sha256: result.sha256,
      chunks: result.chunks,
      destination: result.destination,
      verified: true,
    });
    return;
  }
  throw new FileServiceError('BAD_REQUEST', `unknown file command ${String(command.type)}`);
}

async function connectAgent(snapshot) {
  agentIdentity ??= identityFromSeed(
    'aindy/device/agent-net-worker',
    snapshot.agentNet.identitySeed,
    snapshot.agentNet.deviceId,
  );
  const client = agentClientFor(snapshot, agentIdentity);
  agentUplink = await client.connect();
  agentReconnectAttempts = 0;
  emit('ready', { deviceId, channel: 'agent-net', online: true });
  agentUplink.onDatagram((source, packet) => {
    try {
      const plain = JSON.parse(Buffer.from(decryptMedia(agentIdentity.transportPrivateKey, packet)).toString('utf8'));
      emit('agent-received', {
        channel: 'agent-net',
        from: source,
        id: plain.id ?? null,
        text: typeof plain.text === 'string' ? plain.text : null,
      });
    } catch {
      emit('agent-error', { code: 'DECRYPT_FAILED' });
    }
  });
  agentUplink.on('close', (code) => {
    emit('closed', { channel: 'agent-net', code });
    if (stopping) return;
    if (code === 4410) {
      emit('revoked', { channel: 'agent-net', code, deviceId });
      stop(0);
      return;
    }
    scheduleAgentReconnect(snapshot);
  });
  return client;
}

function scheduleAgentReconnect(snapshot) {
  if (!reconnect || stopping) return;
  const delay = RECONNECT_DELAYS_MS[Math.min(agentReconnectAttempts++, RECONNECT_DELAYS_MS.length - 1)];
  emit('reconnecting', { channel: 'agent-net', inMs: delay, attempt: agentReconnectAttempts });
  setTimeout(() => {
    if (stopping) return;
    connectAgent(snapshot).catch((error) => {
      emit('agent-error', { code: 'RECONNECT_FAILED', message: error.message });
      scheduleAgentReconnect(snapshot);
    });
  }, delay).unref();
}

async function sendAgent(client, to, text, id) {
  const directory = await client.directory();
  const target = directory.find((view) => view.certificate.deviceId === to);
  if (!target) throw new Error('AGENT_NET_PEER_NOT_FOUND');
  const plain = Buffer.from(JSON.stringify({ id, text, fromDeviceId: deviceId }));
  agentUplink.send(to, encryptMedia(target.certificate.transportKey, plain));
}

async function main() {
  emit('starting', { deviceId, gatewayUrl, stateDir });
  let registration = await register();
  if (registration.device?.status === 'active') {
    const loaded = await loadState();
    if (loaded) {
      state = loaded;
      emit('registered', { deviceId, status: 'active', resumed: true });
    } else {
      // The device exists on the relay but this process lost its credential.  Ask the
      // gateway for a fresh one-time join material; the account must authorize again.
      emit('state-missing', { deviceId });
      registration = await register({ rejoin: true });
    }
  }
  if (!state) {
    if (registration.device?.status !== 'pending') throw new Error('DEVICE_REGISTRATION_UNEXPECTED');
    emit('registered', { deviceId, status: 'pending' });
    state = await joinAndSave(registration);
  }
  if (!state.relay || !state.agentNet) throw new Error('STATE_INVALID');

  if (config.fileService) {
    fileService = new ScopedFileService(config.fileService);
    controllerFiles = controllerFileConfig(config.fileService);
    const info = await fileService.start();
    controllerFiles.receiveRootReal = fileService.config.receiveRootReal;
    emit('file-service-ready', {
      workdir: controllerFiles.workdir,
      receiveDir: controllerFiles.receiveDir,
      schemaVersion: info.schemaVersion,
      methods: ['list', 'preview', 'open', 'chunk'],
    });
  }

  const relayConnected = connectRelay(state);
  let agentClient = null;
  if (config.agentNet !== false) {
    agentClient = await connectAgent(state).catch((error) => {
      emit('agent-error', { code: 'CONNECT_FAILED', message: error.message });
      scheduleAgentReconnect(state);
      return null;
    });
  }
  await relayConnected;
  emit('worker-ready', { deviceId, deviceName, platform, files: Boolean(fileService), channels: agentClient ? ['device-link', 'agent-net'] : ['device-link'] });

  const input = createInterface({ input: process.stdin, terminal: false });
  for await (const line of input) {
    if (!line.trim()) continue;
    let command;
    try {
      command = JSON.parse(line);
    } catch {
      emit('error', { code: 'INVALID_COMMAND' });
      continue;
    }
    if (command.type === 'stop') {
      stop(0);
      return;
    }
    if (command.type === 'status') {
      emit('status', {
        deviceId,
        relay: relaySocket?.readyState === WebSocket.OPEN,
        agentNet: Boolean(agentUplink),
        files: Boolean(fileService),
      });
      continue;
    }
    if (command.type === 'send') {
      const id = command.id || randomUUID();
      if (!relaySocket || relaySocket.readyState !== WebSocket.OPEN) {
        emit('error', { code: 'NOT_CONNECTED', id });
        continue;
      }
      relaySocket.send(JSON.stringify({
        v: 1,
        kind: 'push',
        id,
        dst: command.to,
        payload: { channel: 'aindy.preview', text: command.text, fromDeviceId: deviceId },
      }));
      emit('sent', { channel: 'device-link', to: command.to, id, text: command.text });
      continue;
    }
    if (command.type === 'fs-list' || command.type === 'fs-preview' || command.type === 'fs-transfer') {
      const id = command.id || `fs-cmd-${randomUUID()}`;
      try {
        await runFsCommand(command, id);
      } catch (error) {
        emit('fs-error', {
          id,
          to: command.to,
          op: command.type.slice(3),
          path: command.path,
          code: error instanceof FileServiceError ? error.code : 'OPERATION_FAILED',
          message: error instanceof Error ? error.message : String(error),
        });
      }
      continue;
    }
    if (command.type === 'send-agent') {
      const id = command.id || randomUUID();
      if (!agentClient || !agentUplink) {
        emit('error', { code: 'AGENT_NOT_CONNECTED', id });
        continue;
      }
      try {
        await sendAgent(agentClient, command.to, command.text, id);
        emit('sent', { channel: 'agent-net', to: command.to, id, text: command.text });
      } catch (error) {
        emit('error', { code: 'AGENT_SEND_FAILED', id, message: error.message });
      }
    }
  }
}

process.on('SIGTERM', () => stop(0));
process.on('SIGINT', () => stop(0));

try {
  await main();
} catch (error) {
  fatal('WORKER_FAILED', error instanceof Error ? error.message : 'worker failed');
}
