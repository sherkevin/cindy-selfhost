/**
 * Aindy first-preview device gateway.
 *
 * The upstream Device Link relay (`@cindy/device-link-relay`) and Agent-Net relay
 * (`@cindy/agent-net-relay`) already know how to pair devices, route opaque frames and
 * revoke a device.  What they do not know is a self-hosted account: both are provisioned
 * out of band (a static owner user id / credential for Device Link, a static private-network
 * bootstrap for Agent-Net) and neither has a directory backed by this repository's identity
 * service.
 *
 * This gateway is the missing adapter.  It authenticates every request against the
 * selfhost chat service (`GET /v1/me`), keeps one relay pair per account, and maps
 * selfhost account devices onto the upstream pairing protocols.  It does not implement a
 * relay and does not change upstream wire formats: devices talk to the embedded upstream
 * relays directly, using upstream credentials and certificates.
 *
 * The account's relay-side owner identity lives in this process (file mode 0600) so the
 * gateway can administer the relay for the account's devices.  This is a deliberate
 * first-preview trade-off: when the desktop takes over relay ownership, the owner signing
 * key should move to the owner's machine and approvals should be signed there.
 */
import { createHash, createPrivateKey, randomBytes, randomUUID } from 'node:crypto';
import { mkdir, readFile, rename, writeFile } from 'node:fs/promises';
import { createServer } from 'node:http';
import path from 'node:path';
import { createDeviceCredential, hashSecret, initializeRelay, startRelayServer } from '@cindy/device-link-relay';
import { nodeRelayAuthCrypto } from '@cindy/device-link/node-relay-crypto';
import {
  createRelayPairSecret,
  createRelaySigningKey,
  issueRelayDeviceCert,
  verifyRelayPairProof,
} from '@cindy/device-link/relay-auth';
import {
  approveJoin,
  identityFromSeed,
  issueCertificate,
  publicBytes,
  startAgentNetRelay,
  verifyJoinPairingProof,
} from '@cindy/agent-net-relay';
import { AgentNetClient } from '@cindy/agent-net-relay/client';

const CRYPTO = nodeRelayAuthCrypto;
const DEVICE_ID = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/;
const ROOT_PKCS8_PREFIX = Buffer.from('302e020100300506032b657004220420', 'hex');
const MAX_BODY = 64 * 1024;
const STATE_SCHEMA = 1;

class HttpError extends Error {
  constructor(status, code, message = code) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

const fail = (status, code, message) => {
  throw new HttpError(status, code, message);
};

function text(value, limit) {
  if (typeof value !== 'string') return null;
  const trimmed = value.trim();
  return trimmed && trimmed.length <= limit ? trimmed : null;
}

function requireDeviceId(value) {
  return typeof value === 'string' && DEVICE_ID.test(value) ? value : fail(400, 'INVALID_DEVICE_ID');
}

function nowIso() {
  return new Date().toISOString();
}

async function readJson(req) {
  const chunks = [];
  let size = 0;
  for await (const chunk of req) {
    size += chunk.length;
    if (size > MAX_BODY) fail(413, 'PAYLOAD_TOO_LARGE');
    chunks.push(chunk);
  }
  if (size === 0) return {};
  let parsed;
  try {
    parsed = JSON.parse(Buffer.concat(chunks).toString('utf8'));
  } catch {
    fail(400, 'INVALID_JSON');
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) fail(400, 'INVALID_JSON');
  return parsed;
}

function sendJson(res, status, body) {
  const bytes = Buffer.from(JSON.stringify(body));
  res.writeHead(status, {
    'content-type': 'application/json; charset=utf-8',
    'content-length': String(bytes.length),
    'cache-control': 'no-store',
  });
  res.end(bytes);
}

async function requestJson(url, options = {}) {
  let response;
  try {
    response = await fetch(url, options);
  } catch (error) {
    fail(502, 'UPSTREAM_UNREACHABLE', error instanceof Error ? error.message : 'upstream unreachable');
  }
  let body = null;
  try {
    body = await response.json();
  } catch {
    body = null;
  }
  return { status: response.status, ok: response.ok, body };
}

function accountDirectory(stateDir, actorId) {
  const digest = createHash('sha256').update(actorId).digest('hex').slice(0, 24);
  return path.join(stateDir, 'accounts', digest);
}

function rootKeyFromSeed(seed) {
  return createPrivateKey({
    key: Buffer.concat([ROOT_PKCS8_PREFIX, Buffer.from(seed, 'base64url')]),
    format: 'der',
    type: 'pkcs8',
  });
}

function publicView(account) {
  return {
    actorId: account.actorId,
    accountName: account.accountName,
    relay: {
      relayId: account.relay.relayId,
      baseUrl: account.publicRelayUrl ?? account.relay.baseUrl,
      ownerPublicKey: account.relay.ownerPublicKey,
      name: account.relay.name,
    },
    agentNet: {
      networkId: account.agentNet.networkId,
      baseUrl: account.publicAgentNetUrl ?? account.agentNet.baseUrl,
      rootPublicKey: account.agentNet.rootPublicKey,
      name: account.agentNet.name,
    },
  };
}

export async function startGateway(config) {
  if (!config || typeof config.chatBaseUrl !== 'string') throw new Error('chatBaseUrl is required');
  if (typeof config.stateDir !== 'string') throw new Error('stateDir is required');
  const stateDir = path.resolve(config.stateDir);
  await mkdir(stateDir, { recursive: true, mode: 0o700 });
  const stateFile = path.join(stateDir, 'device-state.json');
  let state;
  try {
    state = JSON.parse(await readFile(stateFile, 'utf8'));
    if (state.v !== STATE_SCHEMA || !state.accounts || typeof state.accounts !== 'object') throw new Error('unexpected state');
  } catch (error) {
    if (error?.code !== 'ENOENT') throw error;
    state = { v: STATE_SCHEMA, accounts: {} };
  }
  const runtime = new Map();
  const starting = new Map();
  let save = Promise.resolve();

  function persist() {
    const snapshot = JSON.stringify({ v: STATE_SCHEMA, accounts: state.accounts }, null, 2);
    const tmp = `${stateFile}.${randomUUID()}.tmp`;
    save = save.catch(() => undefined).then(async () => {
      await writeFile(tmp, snapshot, { mode: 0o600, flag: 'w' });
      await rename(tmp, stateFile);
    });
    return save;
  }

  async function chatIdentity(token) {
    const { status, body } = await requestJson(`${config.chatBaseUrl.replace(/\/+$/, '')}/v1/me`, {
      headers: { authorization: `Bearer ${token}` },
    });
    if (status === 401) fail(401, 'INVALID_TOKEN');
    if (!body?.actor?.id) fail(502, 'IDENTITY_UNAVAILABLE', `selfhost identity service answered ${status}`);
    if (body.actor.disabled) fail(403, 'ACCOUNT_DISABLED');
    return { actorId: body.actor.id, name: body.actor.name ?? 'Account', sessionDeviceId: body.deviceId ?? null };
  }

  async function ensureAccount(me) {
    let account = state.accounts[me.actorId];
    if (!account) {
      const dir = accountDirectory(stateDir, me.actorId);
      const relayId = randomUUID();
      const ownerDeviceId = `relay-owner-${relayId}`;
      const ownerKey = createRelaySigningKey(CRYPTO);
      const ownerCredential = createDeviceCredential();
      const ownerCert = issueRelayDeviceCert(CRYPTO, ownerKey.seed, {
        relayId,
        deviceId: ownerDeviceId,
        publicKey: ownerKey.publicKey,
        role: 'owner',
        issuedAt: Date.now(),
      });
      const networkId = `private:${randomUUID()}`;
      const agentOwnerId = `server-owner-${randomUUID()}`;
      const agentOwnerSeed = randomBytes(32).toString('base64url');
      const rootSeed = randomBytes(32).toString('base64url');
      const subject = `selfhost:${me.actorId}`;
      account = {
        actorId: me.actorId,
        accountName: me.name,
        createdAt: nowIso(),
        relay: {
          relayId,
          dataDir: path.join(dir, 'device-link'),
          name: config.relay?.name ?? 'Aindy self-hosted device relay',
          ownerDeviceId,
          ownerCredential: ownerCredential.credential,
          ownerSeed: ownerKey.seed,
          ownerPublicKey: ownerKey.publicKey,
          ownerCert,
          baseUrl: null,
        },
        agentNet: {
          networkId,
          dataDir: path.join(dir, 'agent-net'),
          name: config.agentNet?.name ?? 'Aindy self-hosted Agent-Net',
          subject,
          ownerDeviceId: agentOwnerId,
          ownerIdentitySeed: agentOwnerSeed,
          rootSeed,
          ownerCert: null,
          rootPublicKey: null,
          baseUrl: null,
        },
        devices: {},
      };
      const agentOwner = identityFromSeed('aindy/device/agent-net-owner', agentOwnerSeed, agentOwnerId);
      const root = rootKeyFromSeed(rootSeed);
      account.agentNet.rootPublicKey = publicBytes(root);
      account.agentNet.ownerCert = issueCertificate(root, {
        networkId,
        subject,
        identity: agentOwner,
        role: 'owner',
      });
      state.accounts[me.actorId] = account;
      await persist();
    }
    if (!runtime.has(me.actorId)) {
      let pending = starting.get(me.actorId);
      if (!pending) {
        pending = startAccount(account).finally(() => starting.delete(me.actorId));
        starting.set(me.actorId, pending);
      }
      await pending;
    }
    return account;
  }

  async function startAccount(account) {
    if (runtime.has(account.actorId)) return runtime.get(account.actorId);
    await mkdir(account.relay.dataDir, { recursive: true, mode: 0o700 });
    await mkdir(account.agentNet.dataDir, { recursive: true, mode: 0o700 });
    let relayHandle;
    try {
      await readFile(path.join(account.relay.dataDir, 'relay-state.json'));
      relayHandle = await startRelayServer({
        dataDir: account.relay.dataDir,
        host: config.relay?.host ?? '127.0.0.1',
        port: config.relay?.port ?? 0,
        publicUrl: config.relay?.publicUrl ?? undefined,
      });
    } catch (error) {
      if (error?.code !== 'ENOENT') throw error;
      await initializeRelay({
        dataDir: account.relay.dataDir,
        name: account.relay.name,
        ownerUserId: account.actorId,
        ownerDeviceId: account.relay.ownerDeviceId,
        ownerDeviceName: 'Aindy relay owner',
        ownerCredentialHash: hashSecret(account.relay.ownerCredential),
        relayId: account.relay.relayId,
        ownerPublicKey: account.relay.ownerPublicKey,
        ownerCert: account.relay.ownerCert,
      });
      relayHandle = await startRelayServer({
        dataDir: account.relay.dataDir,
        host: config.relay?.host ?? '127.0.0.1',
        port: config.relay?.port ?? 0,
        publicUrl: config.relay?.publicUrl ?? undefined,
      });
    }
    account.relay.baseUrl = relayHandle.localUrl;
    account.publicRelayUrl = config.relay?.publicUrl ?? null;

    const agentOwner = identityFromSeed(
      'aindy/device/agent-net-owner',
      account.agentNet.ownerIdentitySeed,
      account.agentNet.ownerDeviceId,
    );
    const root = rootKeyFromSeed(account.agentNet.rootSeed);
    const bootstrap = {
      networkId: account.agentNet.networkId,
      name: account.agentNet.name,
      rootPublicKey: account.agentNet.rootPublicKey,
      ownerCertificate: account.agentNet.ownerCert,
    };
    const agentHandle = await startAgentNetRelay({
      dataDir: account.agentNet.dataDir,
      host: config.agentNet?.host ?? '127.0.0.1',
      port: config.agentNet?.port ?? 0,
      mode: 'self-hosted',
      bootstrap,
    });
    account.agentNet.baseUrl = agentHandle.url;
    account.publicAgentNetUrl = config.agentNet?.publicUrl ?? null;
    const ownerClient = new AgentNetClient(
      agentHandle.url,
      agentOwner,
      account.agentNet.ownerCert,
      account.agentNet.rootPublicKey,
      undefined,
      { ownerPinnedHttp: true },
    );
    const entry = {
      relayHandle,
      agentHandle,
      ownerClient,
      root,
      ownerIdentity: agentOwner,
      ownerCredential: account.relay.ownerCredential,
      ownerSeed: account.relay.ownerSeed,
    };
    runtime.set(account.actorId, entry);
    await persist();
    return entry;
  }

  async function ownerRelayRequest(account, method, resource, body) {
    const base = account.relay.baseUrl;
    const response = await requestJson(`${base}${resource}`, {
      method,
      headers: {
        authorization: `CindyRelay ${account.relay.ownerCredential}`,
        ...(body === undefined ? {} : { 'content-type': 'application/json' }),
      },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    if (!response.ok) {
      const code = response.body?.error?.code ?? 'RELAY_REQUEST_FAILED';
      fail(response.status >= 400 ? response.status : 502, code);
    }
    return response.body;
  }

  async function relayPending(account) {
    const body = await ownerRelayRequest(account, 'GET', '/api/device-link/relay/admin/pair-requests');
    return Array.isArray(body?.requests) ? body.requests : [];
  }

  async function agentPending(account, entry) {
    try {
      const body = await entry.ownerClient.request('GET', '/join-requests');
      return Array.isArray(body?.requests) ? body.requests : [];
    } catch (error) {
      fail(502, 'AGENT_NET_UNAVAILABLE', error instanceof Error ? error.message : 'agent-net unavailable');
    }
  }

  async function refreshJoinMaterial(account, entry, device) {
    const now = Date.now();
    let changed = false;
    if (!device.relay.pairSecret || !device.relay.joinCode || (device.relay.joinExpiresAt ?? 0) <= now + 5_000) {
      const created = await ownerRelayRequest(account, 'POST', '/api/device-link/relay/admin/join-codes');
      device.relay.joinCode = created.code;
      device.relay.pairSecret = createRelayPairSecret(CRYPTO);
      device.relay.joinExpiresAt = Date.parse(created.expiresAt);
      device.relay.pairRequestId = null;
      changed = true;
    }
    if (!device.agentNet.joinCode || !device.agentNet.pairingSecret || (device.agentNet.joinExpiresAt ?? 0) <= now + 5_000) {
      const created = await entry.ownerClient.request('POST', '/join-codes');
      device.agentNet.joinCode = created.joinCode;
      device.agentNet.pairingSecret = randomBytes(32).toString('base64url');
      device.agentNet.joinExpiresAt = Number(created.expiresAt);
      device.agentNet.joinRequestId = null;
      changed = true;
    }
    if (changed) await persist();
    return {
      relay: {
        baseUrl: config.relay?.publicUrl ?? account.relay.baseUrl,
        relayId: account.relay.relayId,
        ownerPublicKey: account.relay.ownerPublicKey,
        joinCode: device.relay.joinCode,
        pairSecret: device.relay.pairSecret,
        expiresAt: new Date(device.relay.joinExpiresAt).toISOString(),
      },
      agentNet: {
        baseUrl: config.agentNet?.publicUrl ?? account.agentNet.baseUrl,
        networkId: account.agentNet.networkId,
        rootPublicKey: account.agentNet.rootPublicKey,
        joinCode: device.agentNet.joinCode,
        pairingSecret: device.agentNet.pairingSecret,
        expiresAt: new Date(device.agentNet.joinExpiresAt).toISOString(),
      },
    };
  }

  function deviceView(device, selfId) {
    return {
      deviceId: device.deviceId,
      name: device.name,
      platform: device.platform,
      status: device.status,
      isSelf: device.deviceId === selfId,
      relay: {
        status: device.relay.approvedAt ? 'approved' : device.relay.requestId ? 'requested' : 'not-requested',
        requestedAt: device.relay.requestedAt ?? null,
        approvedAt: device.relay.approvedAt ?? null,
      },
      agentNet: {
        status: device.agentNet.approvedAt ? 'approved' : device.agentNet.requestId ? 'requested' : 'not-requested',
        requestedAt: device.agentNet.requestedAt ?? null,
        approvedAt: device.agentNet.approvedAt ?? null,
      },
      registeredAt: device.registeredAt,
      authorizedAt: device.authorizedAt ?? null,
      revokedAt: device.revokedAt ?? null,
    };
  }

  async function routes(req, res, url) {
    if (req.method === 'GET' && url.pathname === '/v1/device/info') {
      sendJson(res, 200, {
        service: 'aindy-device',
        schema: STATE_SCHEMA,
        capabilities: ['selfhost-identity-binding', 'device-link-relay', 'agent-net-relay', 'account-directory', 'revocation'],
      });
      return;
    }
    if (!url.pathname.startsWith('/v1/device/')) fail(404, 'NOT_FOUND');
    const token = (req.headers.authorization ?? '').replace(/^Bearer\s+/i, '');
    if (!token) fail(401, 'INVALID_TOKEN');
    const me = await chatIdentity(token);

    if (req.method === 'POST' && url.pathname === '/v1/device/register') {
      const body = await readJson(req);
      const account = await ensureAccount(me);
      const entry = runtime.get(account.actorId);
      const requested = body.deviceId ?? me.sessionDeviceId;
      if (!requested) fail(400, 'DEVICE_ID_REQUIRED');
      const deviceId = requireDeviceId(requested);
      if (me.sessionDeviceId && deviceId !== me.sessionDeviceId) fail(403, 'DEVICE_SESSION_MISMATCH');
      const deviceName = text(body.deviceName, 64) ?? `Device ${deviceId.slice(0, 12)}`;
      const platform = text(body.platform, 32) ?? 'unknown';
      const appVersion = text(body.appVersion, 64) ?? 'first-preview';
      let device = account.devices[deviceId];
      if (!device) {
        device = {
          deviceId,
          name: deviceName,
          platform,
          appVersion,
          registeredAt: nowIso(),
          status: 'pending',
          relay: { joinCode: null, pairSecret: null, joinExpiresAt: 0, requestId: null, requestedAt: null, approvedAt: null },
          agentNet: { joinCode: null, pairingSecret: null, joinExpiresAt: 0, requestId: null, requestedAt: null, approvedAt: null },
        };
        account.devices[deviceId] = device;
      } else {
        device.name = deviceName;
        device.platform = platform;
        device.appVersion = appVersion;
      }
      if (device.status === 'revoked') fail(409, 'DEVICE_REVOKED');
      if (device.status === 'active' && body.rejoin !== true) {
        sendJson(res, 200, {
          account: { actorId: account.actorId, name: account.accountName },
          device: deviceView(device, deviceId),
        });
        return;
      }
      // A pending registration, or an explicit rejoin, gets fresh one-time join material.
      device.status = 'pending';
      device.authorizedAt = null;
      device.relay.approvedAt = null;
      device.relay.certificate = null;
      device.relay.publicKey = null;
      device.agentNet.approvedAt = null;
      device.agentNet.certificate = null;
      device.agentNet.signingKey = null;
      device.agentNet.transportKey = null;
      const join = await refreshJoinMaterial(account, entry, device);
      await persist();
      sendJson(res, 200, {
        account: { actorId: account.actorId, name: account.accountName },
        device: deviceView(device, deviceId),
        ...(join ?? {}),
      });
      return;
    }

    // Do not provision an account just because a token was used in an attempt.
    // Authorization, revocation and directory reads only apply to accounts that
    // already registered a device, so a second account cannot cause a relay to be
    // created (and cannot learn whether another account's device exists).
    let account = state.accounts[me.actorId];
    if (!account) {
      if (req.method === 'GET' && url.pathname === '/v1/device/pending') {
        sendJson(res, 200, { pending: [] });
        return;
      }
      if (req.method === 'GET' && url.pathname === '/v1/device/devices') {
        sendJson(res, 200, { account: null, devices: [] });
        return;
      }
      fail(404, 'DEVICE_NOT_REGISTERED');
    }
    account = await ensureAccount(me);
    const entry = runtime.get(account.actorId);

    if (req.method === 'GET' && url.pathname === '/v1/device/pending') {
      const relay = await relayPending(account);
      const agent = await agentPending(account, entry);
      const relayByDevice = new Map(relay.map((request) => [request.deviceId, request]));
      const agentByDevice = new Map(agent.map((request) => [request.deviceId, request]));
      const ids = new Set([...relayByDevice.keys(), ...agentByDevice.keys()]);
      const pending = [...ids].flatMap((deviceId) => {
        const known = account.devices[deviceId];
        if (!known) return [];
        const r = relayByDevice.get(deviceId);
        const a = agentByDevice.get(deviceId);
        if (r) known.relay.requestId = r.requestId;
        if (a) known.agentNet.requestId = a.requestId;
        return [{
          deviceId,
          name: known.name,
          platform: known.platform,
          registeredAt: known.registeredAt,
          relay: r ? { requestId: r.requestId, verifyCode: r.verifyCode, publicKey: r.publicKey, replacesExisting: r.replacesExisting } : null,
          agentNet: a ? { requestId: a.requestId, name: a.name, signingKey: a.signingKey, transportKey: a.transportKey } : null,
        }];
      });
      await persist();
      sendJson(res, 200, { pending });
      return;
    }

    if (req.method === 'POST' && url.pathname === '/v1/device/authorize') {
      const body = await readJson(req);
      const deviceId = requireDeviceId(body.deviceId);
      const device = account.devices[deviceId];
      if (!device) fail(404, 'DEVICE_NOT_REGISTERED');
      if (device.status === 'revoked') fail(409, 'DEVICE_REVOKED');
      const relay = (await relayPending(account)).filter((request) => request.deviceId === deviceId);
      const agent = (await agentPending(account, entry)).filter((request) => request.deviceId === deviceId);
      if (!relay.length) fail(409, 'DEVICE_LINK_REQUEST_NOT_FOUND');
      if (!agent.length) fail(409, 'AGENT_NET_REQUEST_NOT_FOUND');
      if (!device.relay.pairSecret) fail(409, 'JOIN_MATERIAL_EXPIRED');
      if (!device.agentNet.pairingSecret) fail(409, 'JOIN_MATERIAL_EXPIRED');
      // A rejoin can leave a stale request behind. Approve only requests whose proof was
      // made with the current one-time secret; stale proofs cannot sign themselves in.
      let approvedRelay = 0;
      for (const request of relay) {
        if (!verifyRelayPairProof(CRYPTO, device.relay.pairSecret, {
          relayId: account.relay.relayId,
          deviceId,
          publicKey: request.publicKey,
          proof: request.proof,
        })) continue;
        const cert = issueRelayDeviceCert(CRYPTO, account.relay.ownerSeed, {
          relayId: account.relay.relayId,
          deviceId,
          publicKey: request.publicKey,
          role: 'member',
          issuedAt: Date.now(),
        });
        await ownerRelayRequest(account, 'POST', `/api/device-link/relay/admin/pair-requests/${request.requestId}/approve`, { cert });
        device.relay.requestId = request.requestId;
        device.relay.requestedAt = request.createdAt ?? device.relay.requestedAt ?? nowIso();
        device.relay.approvedAt = nowIso();
        device.relay.certificate = cert;
        device.relay.publicKey = request.publicKey;
        approvedRelay++;
      }
      if (!approvedRelay) fail(403, 'DEVICE_LINK_PROOF_INVALID');
      const agentRequest = agent.find((request) =>
        request.networkId === account.agentNet.networkId
        && verifyJoinPairingProof(request, device.agentNet.pairingSecret));
      if (!agentRequest) {
        if (agent.some((request) => request.networkId !== account.agentNet.networkId)) fail(403, 'AGENT_NET_NETWORK_MISMATCH');
        fail(403, 'AGENT_NET_PROOF_INVALID');
      }
      const memberCert = approveJoin(entry.root, agentRequest, device.agentNet.pairingSecret, account.agentNet.subject);
      await entry.ownerClient.request('POST', `/join-requests/${agentRequest.requestId}/approve`, { certificate: memberCert });
      device.agentNet.requestId = agentRequest.requestId;
      device.agentNet.requestedAt = device.agentNet.requestedAt ?? nowIso();
      device.agentNet.approvedAt = nowIso();
      device.agentNet.certificate = memberCert;
      device.agentNet.signingKey = agentRequest.signingKey;
      device.agentNet.transportKey = agentRequest.transportKey;
      device.status = 'active';
      device.authorizedAt = nowIso();
      await persist();
      sendJson(res, 200, { device: deviceView(device, deviceId) });
      return;
    }

    if (req.method === 'GET' && url.pathname === '/v1/device/devices') {
      const relayBody = await ownerRelayRequest(account, 'GET', '/api/device-link/devices');
      const relayDevices = new Map((relayBody?.devices ?? []).map((view) => [view.deviceId, view]));
      let agentDevices = new Map();
      try {
        const views = await entry.ownerClient.directory();
        agentDevices = new Map(views.map((view) => [view.certificate.deviceId, view]));
      } catch (error) {
        fail(502, 'AGENT_NET_UNAVAILABLE', error instanceof Error ? error.message : 'agent-net unavailable');
      }
      const selfId = url.searchParams.get('self') ?? me.sessionDeviceId ?? null;
      const devices = Object.values(account.devices)
        .filter((device) => device.status !== 'revoked')
        .map((device) => ({
          ...deviceView(device, selfId),
          relay: {
            ...deviceView(device, selfId).relay,
            online: Boolean(relayDevices.get(device.deviceId)?.online),
          },
          agentNet: {
            ...deviceView(device, selfId).agentNet,
            online: Boolean(agentDevices.get(device.deviceId)?.online),
          },
        }));
      sendJson(res, 200, { account: publicView(account), devices });
      return;
    }

    const revoke = /^\/v1\/device\/devices\/([^/]+)\/revoke$/.exec(url.pathname);
    if (req.method === 'POST' && revoke) {
      const deviceId = requireDeviceId(decodeURIComponent(revoke[1]));
      const device = account.devices[deviceId];
      if (!device) fail(404, 'DEVICE_NOT_REGISTERED');
      if (device.status === 'revoked') {
        sendJson(res, 200, { device: deviceView(device, deviceId), alreadyRevoked: true });
        return;
      }
      let relayRevoked = false;
      let agentRevoked = false;
      try {
        await ownerRelayRequest(account, 'DELETE', `/api/device-link/devices/${encodeURIComponent(deviceId)}`);
        relayRevoked = true;
      } catch (error) {
        if (error instanceof HttpError && error.status === 404) relayRevoked = true;
        else throw error;
      }
      try {
        await entry.ownerClient.request('DELETE', `/devices/${encodeURIComponent(deviceId)}`);
        agentRevoked = true;
      } catch (error) {
        // A device that never finished joining may be absent from one relay; record it as revoked.
        const code = error && typeof error === 'object' ? (error.code ?? error.message) : '';
        const missing = error instanceof Error && (error.status === 404
          || (error.status === 401 && /DEVICE_UNKNOWN|DEVICE_REVOKED/.test(String(code))));
        if (!missing) fail(502, 'REVOKE_FAILED', error instanceof Error ? error.message : 'revoke failed');
        agentRevoked = true;
      }
      device.status = 'revoked';
      device.revokedAt = nowIso();
      device.relay.joinCode = null;
      device.relay.pairSecret = null;
      device.agentNet.joinCode = null;
      device.agentNet.pairingSecret = null;
      await persist();
      sendJson(res, 200, { device: deviceView(device, deviceId), relayRevoked, agentRevoked });
      return;
    }

    if (req.method === 'GET' && url.pathname === '/v1/device/account') {
      sendJson(res, 200, { account: publicView(account) });
      return;
    }

    fail(404, 'NOT_FOUND');
  }

  // Start relays for every persisted account now.  A restarted gateway must accept
  // reconnecting devices even before an authenticated API request arrives; otherwise
  // their saved relay URLs would stay closed until someone calls the gateway.
  for (const account of Object.values(state.accounts)) {
    await startAccount(account);
  }

  const server = createServer((req, res) => {
    let url;
    try {
      url = new URL(req.url ?? '/', 'http://device.invalid');
    } catch {
      sendJson(res, 400, { error: { code: 'BAD_REQUEST' } });
      return;
    }
    routes(req, res, url).catch((error) => {
      if (res.headersSent) {
        res.destroy();
        return;
      }
      const status = error instanceof HttpError ? error.status : 500;
      const code = error instanceof HttpError ? error.code : 'INTERNAL';
      sendJson(res, status, { error: { code, message: error instanceof Error ? error.message : 'internal error' } });
    });
  });

  const host = config.listen?.host ?? '127.0.0.1';
  const port = config.listen?.port ?? 0;
  await new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(port, host, resolve);
  });
  const address = server.address();
  const url = `http://${host.includes(':') ? `[${host}]` : host}:${address.port}`;
  process.stdout.write(JSON.stringify({ event: 'listening', url, stateDir }) + '\n');

  return {
    url,
    stateDir,
    async close() {
      server.closeIdleConnections();
      await new Promise((resolve) => server.close(() => resolve()));
      for (const entry of runtime.values()) {
        await entry.relayHandle.close().catch(() => undefined);
        await entry.agentHandle.close().catch(() => undefined);
      }
      runtime.clear();
      await save.catch(() => undefined);
    },
  };
}

function parseArgs(argv) {
  const args = {};
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (!arg.startsWith('--')) continue;
    const name = arg.slice(2);
    const value = argv[i + 1];
    if (value === undefined || value.startsWith('--')) throw new Error(`missing value for --${name}`);
    args[name] = value;
    i++;
  }
  return args;
}

if (process.argv[1] && /gateway\.(?:cjs|mjs)$/.test(process.argv[1])) {
  const args = parseArgs(process.argv.slice(2));
  if (!args.config) {
    process.stderr.write('usage: gateway.cjs --config <device.config.json>\n');
    process.exit(2);
  }
  const config = JSON.parse(await readFile(path.resolve(args.config), 'utf8'));
  const gateway = await startGateway(config);
  let closing = false;
  const stop = async () => {
    if (closing) return;
    closing = true;
    await gateway.close();
    process.exit(0);
  };
  process.on('SIGTERM', stop);
  process.on('SIGINT', stop);
}
