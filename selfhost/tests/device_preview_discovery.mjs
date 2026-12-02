/**
 * Fixed v0.1.150 account-directory discovery smoke.
 *
 * Unlike the first-preview smoke, this drives the pinned client contract rather than a
 * parallel REST shape:
 *
 *  - the real `apps/desktop/src/main/device-link/relayAccountPreferences.ts` performs all
 *    account preference HTTP reads/writes (with test stubs for its Electron services);
 *  - the real `packages/device-link/src/relayAccountDirectory.ts` parses/merges/serializes
 *    `relay.offers.v1` and `relay.join.v1`;
 *  - the real `packages/device-link/src/selfHostedRelay.ts` builds/parses the join link,
 *    fetches relay info, submits the pairing request, waits for approval and verifies the
 *    device certificate.
 *
 * The gateway still supplies the one-time join material and performs the member
 * certificate approval, exactly as in the first-preview boundary.
 *
 * Input --config JSON:
 *   {
 *     gatewayUrl, chatBaseUrl,
 *     alpha: { accountToken, ownerToken, phoneToken, actorId },
 *     beta: { token, actorId }
 *   }
 */
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import WebSocket from 'ws';
import {
  RELAY_ACCOUNT_JOIN_TTL_MS,
  RELAY_JOIN_PREFERENCE,
  RELAY_OFFERS_PREFERENCE,
  parseRelayAccountJoinBoard,
  parseRelayAccountOffers,
  serializeRelayAccountJoinBoard,
  withRelayAccountOffer,
} from 'fixture-relay-directory';
import {
  acceptRelayDeviceCert,
  buildRelayJoinLink,
  createRelayJoinIdentity,
  fetchRelayInfo,
  parseRelayJoinLink,
  submitRelayPairRequest,
  waitForRelayApproval,
} from 'fixture-self-hosted-relay';
import { readAccountPreference, updateAccountPreference } from 'fixture-desktop-preferences';
import { createJoinRequest, generateIdentity } from '@cindy/agent-net-relay/client';
import { nodeRelayAuthCrypto } from '@cindy/device-link/node-relay-crypto';
import { createRelaySigningKey } from '@cindy/device-link/relay-auth';

const CRYPTO = nodeRelayAuthCrypto;
const OUTBOUND = new Set();
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const OWNER_DEVICE = 'alpha-disc-owner';
const PHONE_DEVICE = 'alpha-disc-phone';
const OWNER_NAME = 'Alpha discovery owner';
const PHONE_NAME = 'Alpha discovery phone';

function parseArgs(argv) {
  const args = {};
  for (let i = 0; i < argv.length; i++) {
    if (!argv[i].startsWith('--')) continue;
    args[argv[i].slice(2)] = argv[i + 1];
    i++;
  }
  return args;
}

function record(url) {
  try {
    OUTBOUND.add(new URL(url).hostname);
  } catch {
    // The fixed client reports malformed URLs itself.
  }
}

const configPath = parseArgs(process.argv.slice(2)).config;
if (!configPath) throw new Error('--config is required');
const config = JSON.parse(await readFile(configPath, 'utf8'));
const gateway = config.gatewayUrl.replace(/\/+$/, '');
globalThis.__aindyClientConfig = { token: config.alpha.accountToken, chatBaseUrl: config.chatBaseUrl };

async function httpJson(url, { method = 'GET', token, body } = {}) {
  record(url);
  const response = await fetch(url, {
    method,
    headers: {
      ...(token ? { authorization: `Bearer ${token}` } : {}),
      ...(body === undefined ? {} : { 'content-type': 'application/json' }),
    },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  const parsed = await response.json().catch(() => null);
  return { status: response.status, ok: response.ok, body: parsed };
}

async function gatewayCall(pathname, { method = 'GET', token, body } = {}) {
  return httpJson(`${gateway}${pathname}`, { method, token, body });
}

async function gatewayOk(pathname, options) {
  const result = await gatewayCall(pathname, options);
  assert.ok(result.ok, `${pathname} answered ${result.status} ${result.body?.error?.code ?? ''}`);
  return result.body;
}

async function preferenceCall(method, query = '', token, body) {
  return httpJson(`${config.chatBaseUrl}/v1/preferences${query}`, { method, token, body });
}

function setPreferenceAccount(token) {
  globalThis.__aindyClientConfig = { token, chatBaseUrl: config.chatBaseUrl };
}

async function relayFetch(url, init) {
  record(url);
  return fetch(url, init);
}

/** Minimal Device Link relay peer used only to prove the credential routes frames. */
class RelayPeer {
  constructor(baseUrl, credential, deviceId, deviceName) {
    this.baseUrl = baseUrl;
    this.credential = credential;
    this.deviceId = deviceId;
    this.deviceName = deviceName;
    this.messages = [];
    this.waiters = [];
    this.closeEvent = null;
  }

  async connect() {
    record(this.baseUrl);
    this.ws = new WebSocket(`${this.baseUrl.replace(/^http/, 'ws')}/api/device-link/ws`, {
      headers: { authorization: `CindyRelay ${this.credential}` },
    });
    this.closeEvent = new Promise((resolve) => {
      this.ws.once('close', (code, reason) => resolve({ code, reason: reason.toString() }));
    });
    await new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error('relay websocket open timed out')), 10_000);
      this.ws.once('open', () => {
        clearTimeout(timer);
        resolve();
      });
      this.ws.once('unexpected-response', (_request, response) => {
        clearTimeout(timer);
        reject(new Error(`relay websocket rejected with ${response.statusCode}`));
      });
      this.ws.once('error', (error) => {
        clearTimeout(timer);
        reject(error);
      });
    });
    this.ws.on('message', (data) => {
      let message;
      try {
        message = JSON.parse(data.toString());
      } catch {
        return;
      }
      const waiter = this.waiters.find((entry) => entry.predicate(message));
      if (waiter) {
        this.waiters = this.waiters.filter((entry) => entry !== waiter);
        clearTimeout(waiter.timer);
        waiter.resolve(message);
      } else {
        this.messages.push(message);
      }
    });
    this.ws.send(JSON.stringify({
      v: 1,
      kind: 'hello',
      payload: {
        deviceName: this.deviceName,
        platform: 'linux',
        appVersion: 'v0.1.150-preview',
        remoteControlEnabled: true,
        busy: false,
      },
    }));
    return this.wait((message) => message.kind === 'hello-ack', 'hello-ack');
  }

  send(frame) {
    this.ws.send(JSON.stringify({ v: 1, ...frame }));
  }

  wait(predicate, label, timeout = 10_000) {
    const found = this.messages.findIndex(predicate);
    if (found >= 0) return Promise.resolve(this.messages.splice(found, 1)[0]);
    return new Promise((resolve, reject) => {
      const waiter = { predicate, resolve };
      waiter.timer = setTimeout(() => {
        this.waiters = this.waiters.filter((entry) => entry !== waiter);
        reject(new Error(`timed out waiting for ${label}`));
      }, timeout);
      this.waiters.push(waiter);
    });
  }

  async close() {
    if (this.ws && this.ws.readyState <= WebSocket.OPEN) this.ws.close();
    return this.closeEvent ? this.closeEvent : null;
  }
}

/**
 * Provision one device through the exact fixed-client join path, except that the
 * one-time link comes from the gateway instead of a desktop owner's local key.
 */
async function joinDevice(deviceId, deviceName, platform, boundToken) {
  const registration = await gatewayOk('/v1/device/register', {
    method: 'POST',
    token: boundToken ?? config.alpha.accountToken,
    body: { deviceId, deviceName, platform, appVersion: 'v0.1.150-preview' },
  });
  assert.equal(registration.device.deviceId, deviceId);
  const relayKey = createRelaySigningKey(CRYPTO);
  const linkText = buildRelayJoinLink({
    baseUrl: registration.relay.baseUrl,
    code: registration.relay.joinCode,
    ownerPublicKey: registration.relay.ownerPublicKey,
    pairSecret: registration.relay.pairSecret,
    app: 'cindy',
  });
  const link = parseRelayJoinLink(linkText);
  assert.ok(link, 'fixed client could not parse the join link');
  const info = await fetchRelayInfo(relayFetch, link.baseUrl);
  assert.equal(info.relayId, registration.relay.relayId);

  const joinIdentity = createRelayJoinIdentity(CRYPTO, link, info.relayId, deviceId, relayKey);
  const pair = await submitRelayPairRequest(relayFetch, link, {
    deviceId,
    deviceName,
    platform,
    appVersion: 'v0.1.150-preview',
    accountUserId: config.alpha.actorId,
    publicKey: joinIdentity.publicKey,
    proof: joinIdentity.proof,
  });

  // The gateway's authorize step checks both upstream proofs.  Agent-Net material is
  // submitted here so the same account approval covers the device on both relays.
  const agentIdentity = generateIdentity(deviceId);
  const agentJoin = createJoinRequest(
    agentIdentity,
    registration.agentNet.networkId,
    registration.agentNet.joinCode,
    deviceName,
    registration.agentNet.pairingSecret,
  );
  const agentResponse = await httpJson(`${registration.agentNet.baseUrl}/api/agent-net/join`, {
    method: 'POST',
    body: agentJoin,
  });
  assert.ok(agentResponse.ok, `agent-net join answered ${agentResponse.status}`);

  await gatewayOk('/v1/device/authorize', {
    method: 'POST',
    token: config.alpha.accountToken,
    body: { deviceId },
  });

  const approved = await waitForRelayApproval(relayFetch, link, pair, { deadlineMs: 20_000 });
  const cert = acceptRelayDeviceCert(CRYPTO, link, {
    relayId: info.relayId,
    deviceId,
    publicKey: joinIdentity.publicKey,
    cert: approved.cert,
  });
  assert.equal(cert.deviceId, deviceId);
  assert.equal(cert.role, 'member');
  return { registration, credential: approved.credential, cert, link, relayKey };
}

async function publishOffer(account) {
  const offer = {
    ownerDeviceName: OWNER_NAME,
    relayId: account.relay.relayId,
    name: account.relay.name,
    baseUrl: account.relay.baseUrl,
    ownerPublicKey: account.relay.ownerPublicKey,
    kind: 'server',
  };
  setPreferenceAccount(config.alpha.accountToken);
  await updateAccountPreference(RELAY_OFFERS_PREFERENCE, (value) =>
    withRelayAccountOffer(value, OWNER_DEVICE, offer, Date.now()));
  return offer;
}

async function readOffers(token) {
  setPreferenceAccount(token);
  const { value } = await readAccountPreference(RELAY_OFFERS_PREFERENCE);
  return parseRelayAccountOffers(value);
}

async function writeJoinRequest(request) {
  setPreferenceAccount(config.alpha.accountToken);
  await updateAccountPreference(RELAY_JOIN_PREFERENCE, (value) => {
    const board = parseRelayAccountJoinBoard(value, Date.now());
    board.requests[request.deviceId] = request;
    delete board.invites[request.deviceId];
    return serializeRelayAccountJoinBoard(board);
  });
}

async function readJoinBoard(token) {
  setPreferenceAccount(token);
  const { value } = await readAccountPreference(RELAY_JOIN_PREFERENCE);
  return parseRelayAccountJoinBoard(value, Date.now());
}

async function answerJoinRequest(request, registration) {
  const expiresAt = Date.now() + RELAY_ACCOUNT_JOIN_TTL_MS;
  setPreferenceAccount(config.alpha.accountToken);
  await updateAccountPreference(RELAY_JOIN_PREFERENCE, (value) => {
    const board = parseRelayAccountJoinBoard(value, Date.now());
    if (board.requests[request.deviceId]?.requestId !== request.requestId) return undefined;
    board.invites[request.deviceId] = {
      requestId: request.requestId,
      relayId: request.relayId,
      pending: true,
      expiresAt,
    };
    return serializeRelayAccountJoinBoard(board);
  });
  const link = buildRelayJoinLink({
    baseUrl: registration.relay.baseUrl,
    code: registration.relay.joinCode,
    ownerPublicKey: registration.relay.ownerPublicKey,
    pairSecret: registration.relay.pairSecret,
    app: 'cindy',
  });
  await updateAccountPreference(RELAY_JOIN_PREFERENCE, (value) => {
    const board = parseRelayAccountJoinBoard(value, Date.now());
    if (board.requests[request.deviceId]?.requestId !== request.requestId) return undefined;
    board.invites[request.deviceId] = {
      requestId: request.requestId,
      relayId: request.relayId,
      link,
      expiresAt,
    };
    return serializeRelayAccountJoinBoard(board);
  });
  return link;
}

async function openAccountSocket(token) {
  record(config.chatBaseUrl);
  const socket = new WebSocket(`${config.chatBaseUrl.replace(/^http/, 'ws')}/v1/ws`);
  const lines = [];
  const waitFor = (predicate, label, timeout = 10_000) => new Promise((resolve, reject) => {
    const started = Date.now();
    const poll = () => {
      const found = lines.findIndex(predicate);
      if (found >= 0) return resolve(lines.splice(found, 1)[0]);
      if (Date.now() - started > timeout) return reject(new Error(`timed out waiting for ${label}`));
      setTimeout(poll, 25);
    };
    poll();
  });
  socket.on('message', (data) => {
    try {
      lines.push(JSON.parse(data.toString()));
    } catch {
      // ignore malformed frames
    }
  });
  await new Promise((resolve, reject) => {
    socket.once('open', resolve);
    socket.once('error', reject);
  });
  socket.send(JSON.stringify({ type: 'auth', token }));
  const ready = await waitFor((message) => message.type === 'ready', 'chat ready');
  return { socket, actorId: ready.actorId, waitFor };
}

async function main() {
  const accountInfo = await gatewayOk('/v1/device/account', { token: config.alpha.accountToken });
  assert.equal(accountInfo.account.actorId, config.alpha.actorId);

  // ── Fixed client publishes and reads relay.offers.v1 ──────────────────────
  const offer = await publishOffer(accountInfo.account);
  const alphaOffers = await readOffers(config.alpha.accountToken);
  assert.equal(alphaOffers.length, 1);
  assert.deepEqual(
    { relayId: alphaOffers[0].relayId, baseUrl: alphaOffers[0].baseUrl, ownerDeviceId: alphaOffers[0].ownerDeviceId },
    { relayId: offer.relayId, baseUrl: offer.baseUrl, ownerDeviceId: OWNER_DEVICE },
  );
  const betaOffers = await readOffers(config.beta.token);
  assert.deepEqual(betaOffers, [], 'preferences leaked across accounts');
  const betaBoard = await readJoinBoard(config.beta.token);
  assert.deepEqual(betaBoard, { requests: {}, invites: {} }, 'join board leaked across accounts');
  const borrowedActor = await fetch(`${config.chatBaseUrl}/v1/preferences?key=${encodeURIComponent(RELAY_OFFERS_PREFERENCE)}`, {
    headers: {
      authorization: `Bearer ${config.alpha.accountToken}`,
      'x-chat-actor': config.beta.actorId,
    },
  });
  assert.equal(borrowedActor.status, 403);
  assert.equal((await borrowedActor.json())?.error?.code, 'ACCOUNT_SCOPE_REQUIRED');

  // ── Join request -> owner invite, both through the fixed client helpers ──
  const phoneKey = createRelaySigningKey(CRYPTO);
  const request = {
    requestId: randomUUID(),
    deviceId: PHONE_DEVICE,
    deviceName: PHONE_NAME,
    platform: 'android',
    relayId: offer.relayId,
    ownerDeviceId: OWNER_DEVICE,
    publicKey: phoneKey.publicKey,
    createdAt: Date.now(),
  };
  await writeJoinRequest(request);
  const ownerBoard = await readJoinBoard(config.alpha.accountToken);
  assert.equal(ownerBoard.requests[PHONE_DEVICE]?.publicKey, phoneKey.publicKey);

  // The owner side asks the gateway for one-time material, as the desktop owner would
  // ask its local relay for a join code; the link itself travels through preferences.
  const phoneRegistration = await gatewayOk('/v1/device/register', {
    method: 'POST',
    token: config.alpha.accountToken,
    body: { deviceId: PHONE_DEVICE, deviceName: PHONE_NAME, platform: 'android' },
  });
  const linkText = await answerJoinRequest(request, phoneRegistration);
  const phoneBoard = await readJoinBoard(config.alpha.phoneToken);
  const invite = phoneBoard.invites[PHONE_DEVICE];
  assert.ok(invite?.link, 'owner did not write a join link');
  const link = parseRelayJoinLink(invite.link);
  assert.ok(link, 'fixed client could not parse the owner link');
  assert.equal(link.baseUrl, offer.baseUrl);

  // ── Fixed client relay join and approval ─────────────────────────────────
  const info = await fetchRelayInfo(relayFetch, link.baseUrl);
  const phoneJoinIdentity = createRelayJoinIdentity(CRYPTO, link, info.relayId, PHONE_DEVICE, phoneKey);
  const pair = await submitRelayPairRequest(relayFetch, link, {
    deviceId: PHONE_DEVICE,
    deviceName: PHONE_NAME,
    platform: 'android',
    appVersion: 'v0.1.150-preview',
    accountUserId: config.alpha.actorId,
    publicKey: phoneJoinIdentity.publicKey,
    proof: phoneJoinIdentity.proof,
  });
  const phoneAgentIdentity = generateIdentity(PHONE_DEVICE);
  const phoneAgentJoin = createJoinRequest(
    phoneAgentIdentity,
    phoneRegistration.agentNet.networkId,
    phoneRegistration.agentNet.joinCode,
    PHONE_NAME,
    phoneRegistration.agentNet.pairingSecret,
  );
  const phoneAgentResponse = await httpJson(`${phoneRegistration.agentNet.baseUrl}/api/agent-net/join`, {
    method: 'POST',
    body: phoneAgentJoin,
  });
  assert.ok(phoneAgentResponse.ok);
  await gatewayOk('/v1/device/authorize', {
    method: 'POST',
    token: config.alpha.accountToken,
    body: { deviceId: PHONE_DEVICE },
  });
  const phoneApproved = await waitForRelayApproval(relayFetch, link, pair, { deadlineMs: 20_000 });
  const phoneCert = acceptRelayDeviceCert(CRYPTO, link, {
    relayId: info.relayId,
    deviceId: PHONE_DEVICE,
    publicKey: phoneJoinIdentity.publicKey,
    cert: phoneApproved.cert,
  });
  assert.equal(phoneCert.role, 'member');

  // ── Connection and data exchange with the obtained credential ────────────
  const owner = await joinDevice(OWNER_DEVICE, OWNER_NAME, 'linux', config.alpha.ownerToken);
  const ownerPeer = new RelayPeer(accountInfo.account.relay.baseUrl, owner.credential, OWNER_DEVICE, OWNER_NAME);
  const phonePeer = new RelayPeer(accountInfo.account.relay.baseUrl, phoneApproved.credential, PHONE_DEVICE, PHONE_NAME);
  const ownerAck = await ownerPeer.connect();
  const phoneAck = await phonePeer.connect();
  assert.equal(ownerAck.payload.userId, config.alpha.actorId);
  assert.equal(phoneAck.payload.userId, config.alpha.actorId);
  ownerPeer.send({ kind: 'push', id: 'disc-1', dst: PHONE_DEVICE, payload: { channel: 'aindy.discovery', text: 'offer-join' } });
  const delivered = await phonePeer.wait((message) => message.kind === 'push' && message.id === 'disc-1', 'discovery push');
  assert.equal(delivered.src, OWNER_DEVICE);
  assert.equal(delivered.payload.text, 'offer-join');
  phonePeer.send({ kind: 'push', id: 'disc-2', dst: OWNER_DEVICE, payload: { channel: 'aindy.discovery', text: 'joined-via-preferences' } });
  const back = await ownerPeer.wait((message) => message.kind === 'push' && message.id === 'disc-2', 'discovery reply');
  assert.equal(back.src, PHONE_DEVICE);

  // ── Preference contract: revision conflict, idempotency, change event ────
  const conflictKey = 'relay.smoke.conflict.v1';
  const currentRows = await preferenceCall('GET', `?key=${encodeURIComponent(conflictKey)}`, config.alpha.accountToken);
  const currentRevision = currentRows.body[0]?.revision ?? 0;
  const stale = await preferenceCall('POST', '', config.alpha.accountToken, {
    operationId: randomUUID(),
    key: conflictKey,
    expectedRevision: currentRevision + 5,
    value: { v: 1 },
  });
  assert.equal(stale.status, 409);
  assert.equal(stale.body?.error?.code, 'REVISION_CONFLICT');
  assert.equal(stale.body?.error?.details?.revision, currentRevision);

  const idempotentKey = 'relay.smoke.idempotent.v1';
  const operationId = randomUUID();
  const first = await preferenceCall('POST', '', config.alpha.accountToken, {
    operationId,
    key: idempotentKey,
    expectedRevision: 0,
    value: { n: 1 },
  });
  assert.equal(first.status, 200);
  const repeated = await preferenceCall('POST', '', config.alpha.accountToken, {
    operationId,
    key: idempotentKey,
    expectedRevision: 0,
    value: { n: 1 },
  });
  assert.equal(repeated.status, 200);
  assert.equal(repeated.body.revision, first.body.revision);
  const conflictingReplay = await preferenceCall('POST', '', config.alpha.accountToken, {
    operationId,
    key: idempotentKey,
    expectedRevision: 0,
    value: { n: 2 },
  });
  assert.equal(conflictingReplay.status, 409);
  assert.equal(conflictingReplay.body?.error?.code, 'OPERATION_CONFLICT');

  const socket = await openAccountSocket(config.alpha.ownerToken);
  try {
    socket.socket.send(JSON.stringify({ type: 'subscribe', scope: `actor:${socket.actorId}`, after: '0' }));
    setPreferenceAccount(config.alpha.accountToken);
    await updateAccountPreference('relay.smoke.change.v1', () => ({ v: 1, at: Date.now() }));
    const changed = await socket.waitFor(
      (message) => message.type === 'changes'
        && message.changes.some((change) => change.type === 'preference.changed' && change.entityId === 'relay.smoke.change.v1'),
      'preference.changed event',
    );
    assert.ok(changed.changes.some((change) => change.entityId === 'relay.smoke.change.v1'));
  } finally {
    socket.socket.close();
  }

  // ── Account isolation and revocation ─────────────────────────────────────
  const betaAuthorize = await gatewayCall('/v1/device/authorize', {
    method: 'POST',
    token: config.beta.token,
    body: { deviceId: PHONE_DEVICE },
  });
  assert.equal(betaAuthorize.status, 404);
  assert.equal(betaAuthorize.body?.error?.code, 'DEVICE_NOT_REGISTERED');

  const revoke = await gatewayOk(`/v1/device/devices/${encodeURIComponent(PHONE_DEVICE)}/revoke`, {
    method: 'POST',
    token: config.alpha.accountToken,
  });
  assert.equal(revoke.device.status, 'revoked');
  const closed = await Promise.race([phonePeer.closeEvent, sleep(5_000).then(() => null)]);
  assert.equal(closed?.code, 4410);
  const revokedCheck = await fetch(`${accountInfo.account.relay.baseUrl}/api/device-link/devices`, {
    headers: { authorization: `CindyRelay ${phoneApproved.credential}` },
  });
  assert.equal(revokedCheck.status, 401);
  await ownerPeer.close();

  const hosts = [...new Set([...OUTBOUND, ...(globalThis.__aindyPreferenceHosts ?? [])])].sort();
  assert.ok(hosts.every((host) => host === '127.0.0.1' || host === '::1' || host === 'localhost'), `unexpected host ${hosts.join(',')}`);
  return {
    ok: true,
    fixedClientSources: [
      'apps/desktop/src/main/device-link/relayAccountPreferences.ts',
      'packages/device-link/src/relayAccountDirectory.ts',
      'packages/device-link/src/selfHostedRelay.ts',
    ],
    preferences: {
      offersRead: alphaOffers.length,
      joinLinkFromPreferences: true,
      revisionConflict: true,
      operationIdempotency: true,
      changeEvent: true,
      accountIsolation: true,
    },
    connection: {
      credentialIssuedByFixedClientFlow: true,
      dataExchanged: true,
      revokeClosesSession: true,
      revokeInvalidatesCredential: true,
    },
    outboundHosts: hosts,
    officialEndpointsContacted: false,
  };
}

const result = await main();
process.stdout.write(JSON.stringify(result, null, 2) + '\n');
