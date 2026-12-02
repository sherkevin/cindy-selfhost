/**
 * Live, isolated two-account / three-device smoke for the self-hosted device gateway.
 *
 * Built together with the gateway from the pinned upstream packages.  It exercises the
 * actual upstream Device Link relay and Agent-Net relay (pairing, credentials,
 * certificates, WebSocket routing, encrypted datagrams, reconnect and revocation) with
 * identities obtained from the selfhost chat service through the gateway.
 *
 * Input: --config <json> with
 *   { gatewayUrl, accounts: [{ name, token, devices: [{ deviceId, deviceName, platform }] }] }
 *
 * Output: one JSON summary object on stdout.  Credentials, pairing secrets and private
 * keys never appear in it.
 */
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import WebSocket from 'ws';
import {
  AgentNetClient,
  createJoinRequest,
  decryptMedia,
  encryptMedia,
  generateIdentity,
} from '@cindy/agent-net-relay/client';
import { verifyCertificate } from '@cindy/agent-net-relay';
import { nodeRelayAuthCrypto } from '@cindy/device-link/node-relay-crypto';
import { computeRelayPairProof, createRelaySigningKey, verifyRelayDeviceCert } from '@cindy/device-link/relay-auth';

const CRYPTO = nodeRelayAuthCrypto;
const OUTBOUND_HOSTS = new Set();
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const WRONG_PAIRING_SECRET = Buffer.alloc(32, 7).toString('base64url');

function parseArgs(argv) {
  const args = {};
  for (let i = 0; i < argv.length; i++) {
    if (!argv[i].startsWith('--')) continue;
    args[argv[i].slice(2)] = argv[i + 1];
    i++;
  }
  return args;
}

const configPath = parseArgs(process.argv.slice(2)).config;
if (!configPath) throw new Error('--config is required');
const config = JSON.parse(await readFile(configPath, 'utf8'));
const gateway = config.gatewayUrl.replace(/\/+$/, '');

async function call(pathname, options = {}) {
  const url = `${gateway}${pathname}`;
  OUTBOUND_HOSTS.add(new URL(url).hostname);
  const response = await fetch(url, {
    ...options,
    headers: {
      authorization: `Bearer ${options.token}`,
      ...(options.body === undefined ? {} : { 'content-type': 'application/json' }),
    },
    ...(options.body === undefined ? {} : { body: JSON.stringify(options.body) }),
  });
  const body = await response.json().catch(() => null);
  return { status: response.status, ok: response.ok, body };
}

async function callOk(pathname, options) {
  const result = await call(pathname, options);
  assert.ok(result.ok, `${pathname} answered ${result.status} ${result.body?.error?.code ?? ''}`);
  return result.body;
}

async function relayCall(baseUrl, pathname, options = {}) {
  const url = `${baseUrl}${pathname}`;
  OUTBOUND_HOSTS.add(new URL(url).hostname);
  const response = await fetch(url, {
    ...options,
    headers: {
      ...(options.credential ? { authorization: `CindyRelay ${options.credential}` } : {}),
      ...(options.headers ?? {}),
      ...(options.body === undefined ? {} : { 'content-type': 'application/json' }),
    },
    ...(options.body === undefined ? {} : { body: JSON.stringify(options.body) }),
  });
  const body = await response.json().catch(() => null);
  return { status: response.status, ok: response.ok, body };
}

async function agentCall(baseUrl, pathname, body) {
  const url = `${baseUrl}${pathname}`;
  OUTBOUND_HOSTS.add(new URL(url).hostname);
  const response = await fetch(url, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(body),
  });
  const payload = await response.json().catch(() => null);
  return { status: response.status, ok: response.ok, body: payload };
}

/** Minimal Device Link relay peer: the upstream relay wire format, used to prove routing. */
class RelayPeer {
  constructor(baseUrl, credential, device) {
    this.baseUrl = baseUrl;
    this.credential = credential;
    this.device = device;
    this.messages = [];
    this.waiters = [];
    this.ws = null;
    this.closeEvent = null;
  }

  async connect() {
    OUTBOUND_HOSTS.add(new URL(this.baseUrl).hostname);
    const socket = new WebSocket(`${this.baseUrl.replace(/^http/, 'ws')}/api/device-link/ws`, {
      headers: { authorization: `CindyRelay ${this.credential}` },
    });
    this.ws = socket;
    this.closeEvent = new Promise((resolve) => {
      socket.once('close', (code, reason) => resolve({ code, reason: reason.toString() }));
    });
    await new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error('relay websocket open timed out')), 10_000);
      socket.once('open', () => {
        clearTimeout(timer);
        resolve();
      });
      socket.once('unexpected-response', (_req, res) => {
        clearTimeout(timer);
        reject(new Error(`relay websocket rejected with ${res.statusCode}`));
      });
      socket.once('error', (error) => {
        clearTimeout(timer);
        reject(error);
      });
    });
    socket.on('message', (data) => {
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
    socket.send(JSON.stringify({
      v: 1,
      kind: 'hello',
      payload: {
        deviceName: this.device.deviceName,
        platform: this.device.platform,
        appVersion: 'device-preview',
        remoteControlEnabled: true,
        busy: false,
      },
    }));
    const ack = await this.wait((message) => message.kind === 'hello-ack', 'hello-ack');
    return ack;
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
    if (this.closeEvent) return this.closeEvent;
    return null;
  }

  async terminate() {
    this.ws?.terminate();
  }
}

async function register(account, device) {
  const result = await callOk('/v1/device/register', {
    method: 'POST',
    token: account.token,
    body: {
      deviceId: device.deviceId,
      deviceName: device.deviceName,
      platform: device.platform,
      appVersion: 'device-preview',
    },
  });
  return result;
}

async function submitDeviceLinkPair(registration, device, secretOverride) {
  const relay = registration.relay;
  assert.ok(relay?.joinCode && relay?.pairSecret, 'gateway did not return Device Link join material');
  const key = createRelaySigningKey(CRYPTO);
  const proof = computeRelayPairProof(CRYPTO, secretOverride ?? relay.pairSecret, {
    relayId: relay.relayId,
    deviceId: device.deviceId,
    publicKey: key.publicKey,
  });
  const response = await relayCall(relay.baseUrl, '/api/device-link/relay/pair', {
    method: 'POST',
    body: {
      code: relay.joinCode,
      deviceId: device.deviceId,
      deviceName: device.deviceName,
      platform: device.platform,
      appVersion: 'device-preview',
      accountUserId: registration.account.actorId,
      publicKey: key.publicKey,
      proof,
    },
  });
  assert.ok(response.ok, `pair request rejected: ${response.status} ${response.body?.error?.code ?? ''}`);
  return { key, ...response.body };
}

async function submitAgentJoin(registration, identity, device, secretOverride) {
  const agent = registration.agentNet;
  assert.ok(agent?.joinCode && agent?.pairingSecret, 'gateway did not return Agent-Net join material');
  const request = createJoinRequest(
    identity,
    agent.networkId,
    agent.joinCode,
    device.deviceName,
    secretOverride ?? agent.pairingSecret,
  );
  const response = await agentCall(agent.baseUrl, '/api/agent-net/join', request);
  assert.ok(response.ok, `agent-net join rejected: ${response.status} ${response.body?.error?.code ?? ''}`);
  return { request, ...response.body };
}

async function pollDeviceLink(registration, pair, device) {
  const response = await relayCall(
    registration.relay.baseUrl,
    `/api/device-link/relay/pair/${encodeURIComponent(pair.requestId)}?wait=20`,
    {
      method: 'GET',
      headers: { 'x-cindy-relay-poll-token': pair.pollToken },
    },
  );
  assert.ok(response.ok, `pair poll failed: ${response.status}`);
  assert.equal(response.body.status, 'approved');
  const cert = verifyRelayDeviceCert(CRYPTO, registration.relay.ownerPublicKey, registration.relay.relayId, response.body.cert);
  assert.ok(cert, 'relay returned a certificate the owner did not issue');
  assert.equal(cert.deviceId, device.deviceId);
  assert.equal(cert.role, 'member');
  return { credential: response.body.credential, cert };
}

async function pollAgentJoin(registration, join, identity, device) {
  let result;
  for (let attempt = 0; attempt < 20; attempt++) {
    result = await agentCall(registration.agentNet.baseUrl, '/api/agent-net/join/status', {
      networkId: registration.agentNet.networkId,
      requestId: join.requestId,
      pollToken: join.pollToken,
    });
    assert.ok(result.ok, `agent-net join status failed: ${result.status}`);
    if (result.body.status !== 'pending') break;
    await sleep(100);
  }
  assert.equal(result.body.status, 'approved');
  assert.ok(verifyCertificate(registration.agentNet.rootPublicKey, result.body.certificate), 'agent-net certificate did not verify');
  assert.equal(result.body.certificate.deviceId, device.deviceId);
  return result.body.certificate;
}

async function joinDevice(account, device, options = {}) {
  const registration = await register(account, device);
  assert.equal(registration.device.deviceId, device.deviceId);
  assert.ok(['pending', 'active'].includes(registration.device.status));
  const identity = generateIdentity(device.deviceId);
  const pair = await submitDeviceLinkPair(registration, device, options.relaySecret);
  const join = await submitAgentJoin(registration, identity, device, options.agentSecret);
  const pending = await callOk('/v1/device/pending', { token: account.token });
  assert.ok(pending.pending.some((entry) => entry.deviceId === device.deviceId), 'pending request missing from account directory');
  const authorized = await call('/v1/device/authorize', {
    method: 'POST',
    token: account.token,
    body: { deviceId: device.deviceId },
  });
  if (options.expectAuthorizeFailure) {
    assert.equal(authorized.status, 403);
    assert.equal(authorized.body?.error?.code, options.expectAuthorizeFailure);
    return { registration, denied: true };
  }
  assert.ok(authorized.ok, `authorize answered ${authorized.status} ${authorized.body?.error?.code ?? ''}`);
  assert.equal(authorized.body.device.status, 'active');
  const relayCredential = await pollDeviceLink(registration, pair, device);
  const agentCertificate = await pollAgentJoin(registration, join, identity, device);
  return { registration, identity, relay: relayCredential, agentNet: agentCertificate };
}

function summaryDevice(label, joined) {
  return {
    label,
    deviceId: joined.registration.device.deviceId,
    relayCertRole: joined.relay.cert.role,
    agentNetCertRole: joined.agentNet.role,
    credentialBytes: joined.relay.credential.length,
  };
}

async function main() {
  const info = await callOk('/v1/device/info');
  assert.equal(info.service, 'aindy-device');
  assert.ok(info.capabilities.includes('selfhost-identity-binding'));

  const [alpha, beta] = config.accounts;
  assert.ok(alpha && beta && alpha.devices.length === 3 && beta.devices.length === 1, 'expected 3 alpha devices and 1 beta device');

  // ── Same-account pairing and identity binding ─────────────────────────────
  // The owner's token is a real device-bound chat session; naming another device is refused.
  assert.ok(config.alphaSessionToken, 'device-bound session token missing');
  const wrongDevice = await call('/v1/device/register', {
    method: 'POST',
    token: config.alphaSessionToken,
    body: { deviceId: 'alpha-not-the-session-device', deviceName: 'Wrong device', platform: 'linux' },
  });
  assert.equal(wrongDevice.status, 403);
  assert.equal(wrongDevice.body?.error?.code, 'DEVICE_SESSION_MISMATCH');
  const alphaBound = { ...alpha, token: config.alphaSessionToken };
  const alphaOwner = await joinDevice(alphaBound, alpha.devices[0]);
  const alphaPhone = await joinDevice(alpha, alpha.devices[1]);
  const alphaLaptop = await joinDevice(alpha, alpha.devices[2]);
  const betaPc = await joinDevice(beta, beta.devices[0]);

  const alphaDirectory = await callOk('/v1/device/devices', { token: alpha.token });
  assert.deepEqual(
    alphaDirectory.devices.map((device) => device.deviceId).sort(),
    alpha.devices.map((device) => device.deviceId).sort(),
  );
  assert.ok(alphaDirectory.devices.every((device) => device.status === 'active'));
  // Re-registering an active device is idempotent and does not hand out a second credential.
  const repeated = await register(alpha, alpha.devices[1]);
  assert.equal(repeated.device.status, 'active');
  assert.equal(repeated.relay, undefined);
  assert.equal(repeated.agentNet, undefined);
  const betaDirectory = await callOk('/v1/device/devices', { token: beta.token });
  assert.deepEqual(betaDirectory.devices.map((device) => device.deviceId), [beta.devices[0].deviceId]);
  assert.ok(!betaDirectory.devices.some((device) => alpha.devices.some((entry) => entry.deviceId === device.deviceId)));

  // ── Cross-account denial ─────────────────────────────────────────────────
  // A leaked join code still cannot admit a different account: the upstream relay compares
  // the claimed account with the relay owner.
  const leaked = await register(alpha, {
    deviceId: 'alpha-unused-device',
    deviceName: 'Unused alpha device',
    platform: 'linux',
  });
  const intruderKey = createRelaySigningKey(CRYPTO);
  const intruderProof = computeRelayPairProof(CRYPTO, leaked.relay.pairSecret, {
    relayId: leaked.relay.relayId,
    deviceId: 'beta-intruder',
    publicKey: intruderKey.publicKey,
  });
  const crossAccount = await relayCall(leaked.relay.baseUrl, '/api/device-link/relay/pair', {
    method: 'POST',
    body: {
      code: leaked.relay.joinCode,
      deviceId: 'beta-intruder',
      deviceName: 'Beta intruder',
      platform: 'linux',
      appVersion: 'device-preview',
      accountUserId: betaDirectory.account.actorId,
      publicKey: intruderKey.publicKey,
      proof: intruderProof,
    },
  });
  assert.equal(crossAccount.status, 403);
  assert.equal(crossAccount.body?.error?.code, 'ACCOUNT_MISMATCH');

  const wrongAccountView = await call('/v1/device/devices', { token: beta.token });
  assert.equal(wrongAccountView.status, 200);
  const wrongAccountAuthorize = await call('/v1/device/authorize', {
    method: 'POST',
    token: beta.token,
    body: { deviceId: alpha.devices[1].deviceId },
  });
  assert.equal(wrongAccountAuthorize.status, 404);
  assert.equal(wrongAccountAuthorize.body?.error?.code, 'DEVICE_NOT_REGISTERED');

  const alphaRelayWithBetaCredential = await relayCall(alphaOwner.registration.relay.baseUrl, '/api/device-link/devices', {
    credential: betaPc.relay.credential,
  });
  assert.equal(alphaRelayWithBetaCredential.status, 401);

  // ── Authorization denial: correct account, wrong pairing proofs ──────────
  const denied = await joinDevice(alpha, {
    deviceId: 'alpha-denied-device',
    deviceName: 'Denied device',
    platform: 'linux',
  }, { agentSecret: WRONG_PAIRING_SECRET, expectAuthorizeFailure: 'AGENT_NET_PROOF_INVALID' });
  assert.ok(denied.denied);
  const deniedRelay = await joinDevice(alpha, {
    deviceId: 'alpha-denied-relay',
    deviceName: 'Denied relay device',
    platform: 'linux',
  }, { relaySecret: WRONG_PAIRING_SECRET, expectAuthorizeFailure: 'DEVICE_LINK_PROOF_INVALID' });
  assert.ok(deniedRelay.denied);
  for (const deviceId of ['alpha-denied-device', 'alpha-denied-relay']) {
    const revoked = await callOk(`/v1/device/devices/${encodeURIComponent(deviceId)}/revoke`, {
      method: 'POST',
      token: alpha.token,
    });
    assert.equal(revoked.device.status, 'revoked');
  }

  // ── Device Link data path, discovery, authorization, reconnect ───────────
  const relayBase = alphaOwner.registration.relay.baseUrl;
  const ownerPeer = new RelayPeer(relayBase, alphaOwner.relay.credential, alpha.devices[0]);
  const phonePeer = new RelayPeer(relayBase, alphaPhone.relay.credential, alpha.devices[1]);
  const ownerAck = await ownerPeer.connect();
  const phoneAck = await phonePeer.connect();
  assert.equal(ownerAck.payload.userId, alphaDirectory.account.actorId);
  assert.equal(phoneAck.payload.userId, alphaDirectory.account.actorId);
  assert.equal(ownerAck.payload.deviceId, alpha.devices[0].deviceId);
  assert.equal(phoneAck.payload.deviceId, alpha.devices[1].deviceId);

  const discovery = await relayCall(relayBase, '/api/device-link/devices', { credential: ownerPeer.credential });
  assert.ok(discovery.ok);
  const discovered = discovery.body.devices.map((device) => device.deviceId);
  for (const device of alpha.devices) assert.ok(discovered.includes(device.deviceId), `directory missing ${device.deviceId}`);
  assert.equal(discovery.body.devices.find((device) => device.deviceId === alpha.devices[0].deviceId).isSelf, true);

  ownerPeer.send({ kind: 'push', id: 'demo-1', dst: alpha.devices[1].deviceId, payload: { channel: 'aindy.demo', text: 'owner->phone' } });
  const toPhone = await phonePeer.wait((message) => message.kind === 'push' && message.id === 'demo-1', 'push owner->phone');
  assert.equal(toPhone.src, alpha.devices[0].deviceId);
  assert.equal(toPhone.dst, alpha.devices[1].deviceId);
  assert.deepEqual(toPhone.payload, { channel: 'aindy.demo', text: 'owner->phone' });

  phonePeer.send({ kind: 'push', id: 'demo-2', dst: alpha.devices[0].deviceId, payload: { channel: 'aindy.demo', text: 'phone->owner' } });
  const toOwner = await ownerPeer.wait((message) => message.kind === 'push' && message.id === 'demo-2', 'push phone->owner');
  assert.equal(toOwner.src, alpha.devices[1].deviceId);
  assert.deepEqual(toOwner.payload, { channel: 'aindy.demo', text: 'phone->owner' });

  // Remote-control switch is enforced by the upstream relay for control frames.
  phonePeer.send({ kind: 'presence-set', payload: { remoteControlEnabled: false } });
  await sleep(150);
  ownerPeer.send({ kind: 'invoke', id: 'demo-control', dst: alpha.devices[1].deviceId, payload: { channel: 'demo.invoke', args: [] } });
  const disabled = await ownerPeer.wait((message) => message.kind === 'relay-error' && message.id === 'demo-control', 'REMOTE_DISABLED');
  assert.equal(disabled.payload.code, 'REMOTE_DISABLED');
  phonePeer.send({ kind: 'presence-set', payload: { remoteControlEnabled: true } });
  await sleep(150);

  // Reconnect: a disconnected target is reported offline, then routes again after hello.
  await phonePeer.close();
  await sleep(150);
  ownerPeer.send({ kind: 'push', id: 'demo-offline', dst: alpha.devices[1].deviceId, payload: { channel: 'aindy.demo' } });
  const offline = await ownerPeer.wait((message) => message.kind === 'relay-error' && message.id === 'demo-offline', 'DEVICE_OFFLINE');
  assert.equal(offline.payload.code, 'DEVICE_OFFLINE');
  const phoneReconnected = new RelayPeer(relayBase, alphaPhone.relay.credential, alpha.devices[1]);
  const phoneAck2 = await phoneReconnected.connect();
  assert.equal(phoneAck2.payload.deviceId, alpha.devices[1].deviceId);
  ownerPeer.send({ kind: 'push', id: 'demo-3', dst: alpha.devices[1].deviceId, payload: { channel: 'aindy.demo', text: 'after-reconnect' } });
  const reconnected = await phoneReconnected.wait((message) => message.kind === 'push' && message.id === 'demo-3', 'push after reconnect');
  assert.equal(reconnected.payload.text, 'after-reconnect');

  // ── Agent-Net data path, directory, reconnect ────────────────────────────
  const ownerAgent = new AgentNetClient(
    alphaOwner.registration.agentNet.baseUrl,
    alphaOwner.identity,
    alphaOwner.agentNet,
    alphaOwner.registration.agentNet.rootPublicKey,
  );
  const phoneAgent = new AgentNetClient(
    alphaPhone.registration.agentNet.baseUrl,
    alphaPhone.identity,
    alphaPhone.agentNet,
    alphaPhone.registration.agentNet.rootPublicKey,
  );
  const ownerAgentDirectory = await ownerAgent.directory();
  const phoneView = ownerAgentDirectory.find((view) => view.certificate.deviceId === alpha.devices[1].deviceId);
  assert.ok(phoneView, 'agent-net directory missing the phone');
  assert.equal(phoneView.online, false);
  const ownerView = (await phoneAgent.directory()).find((view) => view.certificate.deviceId === alpha.devices[0].deviceId);
  assert.ok(ownerView, 'agent-net directory missing the owner device');

  const ownerUplink = await ownerAgent.connect();
  const phoneUplink = await phoneAgent.connect();
  try {
    const fromOwner = new Promise((resolve) => ownerUplink.onDatagram((source, packet) => resolve({ source, packet })));
    const payload = Buffer.from(JSON.stringify({ correlationId: randomUUID(), task: 'aindy synthetic task' }));
    const encrypted = encryptMedia(ownerView.certificate.transportKey, payload);
    phoneUplink.send(alpha.devices[0].deviceId, encrypted);
    const received = await Promise.race([
      fromOwner,
      sleep(10_000).then(() => {
        throw new Error('agent-net datagram timed out');
      }),
    ]);
    assert.equal(received.source, alpha.devices[1].deviceId);
    assert.deepEqual(JSON.parse(Buffer.from(decryptMedia(alphaOwner.identity.transportPrivateKey, received.packet)).toString('utf8')), JSON.parse(payload.toString('utf8')));

    const toPhone = new Promise((resolve) => phoneUplink.onDatagram((source, packet) => resolve({ source, packet })));
    const reply = Buffer.from(JSON.stringify({ correlationId: JSON.parse(payload.toString('utf8')).correlationId, reviewed: true }));
    ownerUplink.send(alpha.devices[1].deviceId, encryptMedia(phoneView.certificate.transportKey, reply));
    const answer = await Promise.race([
      toPhone,
      sleep(10_000).then(() => {
        throw new Error('agent-net reply timed out');
      }),
    ]);
    assert.equal(answer.source, alpha.devices[0].deviceId);
    assert.deepEqual(JSON.parse(Buffer.from(decryptMedia(alphaPhone.identity.transportPrivateKey, answer.packet)).toString('utf8')), JSON.parse(reply.toString('utf8')));
    ownerUplink.close();
    phoneUplink.close();

    const ownerUplink2 = await ownerAgent.connect();
    const phoneUplink2 = await phoneAgent.connect();
    try {
      const again = new Promise((resolve) => phoneUplink2.onDatagram((source, packet) => resolve({ source, packet })));
      ownerUplink2.send(alpha.devices[1].deviceId, encryptMedia(phoneView.certificate.transportKey, Buffer.from('after-reconnect')));
      const after = await Promise.race([
        again,
        sleep(10_000).then(() => {
          throw new Error('agent-net reconnect timed out');
        }),
      ]);
      assert.equal(after.source, alpha.devices[0].deviceId);
      assert.equal(Buffer.from(decryptMedia(alphaPhone.identity.transportPrivateKey, after.packet)).toString('utf8'), 'after-reconnect');
    } finally {
      ownerUplink2.close();
      phoneUplink2.close();
    }
  } finally {
    // The uplinks are closed on each branch; this is a safety net for assertion failures.
    ownerUplink.close();
    phoneUplink.close();
  }

  // ── Revocation invalidates both relays and the open sessions ─────────────
  const laptopPeer = new RelayPeer(relayBase, alphaLaptop.relay.credential, alpha.devices[2]);
  await laptopPeer.connect();
  const laptopAgent = new AgentNetClient(
    alphaLaptop.registration.agentNet.baseUrl,
    alphaLaptop.identity,
    alphaLaptop.agentNet,
    alphaLaptop.registration.agentNet.rootPublicKey,
  );
  const laptopUplink = await laptopAgent.connect();
  const laptopClose = new Promise((resolve) => laptopUplink.once('close', (code) => resolve(code)));
  const revoke = await callOk(`/v1/device/devices/${encodeURIComponent(alpha.devices[2].deviceId)}/revoke`, {
    method: 'POST',
    token: alpha.token,
  });
  assert.equal(revoke.device.status, 'revoked');
  assert.equal(revoke.relayRevoked, true);
  assert.equal(revoke.agentRevoked, true);

  const relayClosed = await Promise.race([laptopPeer.closeEvent, sleep(5_000).then(() => null)]);
  assert.equal(relayClosed?.code, 4410, 'open Device Link session was not closed as removed');
  const agentClosed = await Promise.race([laptopClose, sleep(5_000).then(() => null)]);
  assert.equal(agentClosed, 4410, 'open Agent-Net session was not closed as removed');
  const revokedCredential = await relayCall(relayBase, '/api/device-link/devices', { credential: alphaLaptop.relay.credential });
  assert.equal(revokedCredential.status, 401);
  const revokedAgent = await laptopAgent.directory().then(() => null, (error) => error);
  assert.ok(revokedAgent, 'revoked Agent-Net device still read the directory');
  assert.equal(revokedAgent.status, 401);

  // The remaining devices still work after revocation.
  ownerPeer.send({ kind: 'push', id: 'demo-4', dst: alpha.devices[1].deviceId, payload: { channel: 'aindy.demo', text: 'still-works' } });
  const stillWorks = await phoneReconnected.wait((message) => message.kind === 'push' && message.id === 'demo-4', 'push after revoke');
  assert.equal(stillWorks.payload.text, 'still-works');
  assert.equal(revoke.relayRevoked && revoke.agentRevoked, true);

  await ownerPeer.close();
  await phoneReconnected.close();
  laptopUplink.close();

  const hosts = [...OUTBOUND_HOSTS].sort();
  assert.ok(hosts.every((host) => host === '127.0.0.1' || host === '::1' || host === 'localhost'), `unexpected outbound host ${hosts.join(',')}`);
  return {
    ok: true,
    accounts: [
      { name: 'alpha', actorId: alphaDirectory.account.actorId, devices: alpha.devices.length },
      { name: 'beta', actorId: betaDirectory.account.actorId, devices: beta.devices.length },
    ],
    pairings: [alphaOwner, alphaPhone, alphaLaptop, betaPc].map((joined, index) =>
      summaryDevice(['alpha-owner', 'alpha-phone', 'alpha-laptop', 'beta-pc'][index], joined)),
    checks: {
      identityBinding: true,
      discovery: true,
      sameAccountRouting: true,
      crossAccountDenied: true,
      wrongProofDenied: true,
      remoteControlGate: true,
      websocketReconnect: true,
      agentNetEncryptedDatagram: true,
      agentNetReconnect: true,
      revocation: true,
      revocationClosesSession: true,
      revocationInvalidatesCredential: true,
    },
    outboundHosts: hosts,
    officialEndpointsContacted: false,
  };
}

const result = await main();
process.stdout.write(JSON.stringify(result, null, 2) + '\n');
