import assert from 'node:assert/strict';
import { generateKeyPairSync, randomBytes, randomUUID } from 'node:crypto';
import { createInterface } from 'node:readline';
import {
  AgentNetClient, approveJoin, createJoinRequest, decryptMedia, encryptMedia,
  generateIdentity, issueCertificate, pollJoin, publicBytes, submitJoin,
} from '@cindy/agent-net-relay/client';
import { startAgentNetRelay } from 'fixture-relay-server';

const ownerId = 'linux-project-lead';
const memberId = 'windows-reviewer';
const task = 'Please review the synthetic sample.';
const review = 'Synthetic sample reviewed.';
const input = createInterface({ input: process.stdin, terminal: false });
const instructions = input[Symbol.asyncIterator]();
const deadline = setTimeout(() => {
  console.error('Fixture timed out.');
  process.exit(1);
}, 75000);

function report(type, fields = {}) {
  process.stdout.write(JSON.stringify({ type, ...fields }) + '\n');
}
async function read(expected) {
  const line = await instructions.next();
  assert.ok(!line.done, 'Control channel closed');
  const message = JSON.parse(line.value);
  assert.equal(message.type, expected);
  return message;
}
function receive(uplink) {
  return new Promise(resolve => uplink.onDatagram((source, packet) => resolve({ source, packet })));
}
function unpack(identity, packet) {
  return JSON.parse(Buffer.from(decryptMedia(identity.transportPrivateKey, packet)).toString('utf8'));
}
function pack(key, fields) {
  return encryptMedia(key, Buffer.from(JSON.stringify(fields)));
}

async function linuxOwner(dataDir) {
  assert.equal(process.platform, 'linux');
  const root = generateKeyPairSync('ed25519').privateKey;
  const rootPublicKey = publicBytes(root);
  const networkId = 'fixture-' + randomUUID();
  const secret = randomBytes(32).toString('base64url');
  const identity = generateIdentity(ownerId);
  const certificate = issueCertificate(root, { networkId, subject: 'interop-fixture', identity, role: 'owner' });
  const relay = await startAgentNetRelay({
    host: '127.0.0.1', port: 0, mode: 'self-hosted', dataDir,
    bootstrap: { networkId, name: 'Isolated fixture', rootPublicKey, ownerCertificate: certificate },
  });
  let uplink;
  try {
    const url = new URL(relay.url);
    assert.equal(url.hostname, '127.0.0.1');
    assert.equal(relay.udpAddress, null);
    const owner = new AgentNetClient(relay.url, identity, certificate, rootPublicKey);
    const { joinCode } = await owner.request('POST', '/join-codes');
    uplink = await owner.connect();
    const incoming = receive(uplink);
    report('ready', { port: Number(url.port), rootPublicKey, secret, joinCode, networkId });

    const { request } = await read('approve');
    assert.equal(request.deviceId, memberId);
    assert.equal(request.name, 'Review engineer');
    assert.equal(request.networkId, networkId);
    const memberCertificate = approveJoin(root, request, secret, certificate.subject);
    assert.equal(memberCertificate.role, 'member');
    await owner.request('POST', '/join-requests/' + request.requestId + '/approve', { certificate: memberCertificate });
    report('approved');

    const { source, packet } = await incoming;
    assert.equal(source, memberId);
    const envelope = unpack(identity, packet);
    assert.equal(envelope.task, task);
    assert.match(envelope.correlationId, /^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/);
    const reply = pack(memberCertificate.transportKey, { correlationId: envelope.correlationId, review });
    uplink.send(memberId, reply);
    report('owner-received', {
      platform: process.platform, node: process.version, role: certificate.role, source,
      correlationId: envelope.correlationId, encryptedBytesReceived: packet.length, encryptedBytesSent: reply.length,
    });
    await read('finish');
  } finally {
    uplink?.close();
    await relay.close();
  }
}

async function windowsReviewer() {
  assert.equal(process.platform, 'win32');
  const { base, networkId, rootPublicKey, joinCode, secret } = await read('begin');
  assert.equal(new URL(base).hostname, '127.0.0.1');
  const identity = generateIdentity(memberId);
  const request = createJoinRequest(identity, networkId, joinCode, 'Review engineer', secret);
  const enrollment = await submitJoin(base, request);
  assert.equal(enrollment.requestId, request.requestId);
  report('approve', { request });
  await read('approved');
  const polled = await pollJoin(base, rootPublicKey, networkId, request.requestId, enrollment.pollToken);
  assert.equal(polled.status, 'approved');
  assert.equal(polled.certificate.role, 'member');
  const member = new AgentNetClient(base, identity, polled.certificate, rootPublicKey);
  const lead = (await member.directory()).find(entry => entry.certificate.deviceId === ownerId);
  assert.equal(lead?.certificate.role, 'owner');
  const uplink = await member.connect();
  try {
    const incoming = receive(uplink);
    const correlationId = randomUUID();
    const packet = pack(lead.certificate.transportKey, { correlationId, task });
    uplink.send(ownerId, packet);
    const reply = await incoming;
    assert.equal(reply.source, ownerId);
    assert.deepEqual(unpack(identity, reply.packet), { correlationId, review });
    report('member-received', {
      platform: process.platform, node: process.version, role: polled.certificate.role, source: reply.source,
      correlationId, encryptedBytesReceived: reply.packet.length, encryptedBytesSent: packet.length,
    });
  } finally {
    uplink.close();
  }
}

const mode = process.argv[2];
Promise.resolve().then(async () => {
  if (mode === 'linux') await linuxOwner(process.argv[3]);
  else if (mode === 'windows') await windowsReviewer();
  else throw new Error('Expected linux or windows.');
}).catch(error => {
  console.error(error.name + ': ' + error.message);
  process.exitCode = 1;
}).finally(() => {
  clearTimeout(deadline);
  input.close();
});
