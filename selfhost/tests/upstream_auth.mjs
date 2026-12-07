// Only the fixture orchestrator can supply these temporary loopback endpoints.
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { createRequire } from 'node:module';
import { createInterface } from 'node:readline/promises';

const sdk = createRequire(import.meta.url)(process.argv[2]);
const { CindyAuthClient, AuthApiError, discoverEmailLogin } = sdk;
const apiOrigin = new URL(process.env.AUTH_TEST_API);
const chatOrigin = new URL(process.env.AUTH_TEST_CHAT);
for (const url of [apiOrigin, chatOrigin]) {
  assert.equal(url.protocol, 'https:');
  assert.equal(url.hostname, '127.0.0.1');
}
const email = process.env.AUTH_TEST_EMAIL;
const headersObserved = [];
async function directFetch(url, options) {
  assert.equal(new URL(url).origin, apiOrigin.origin);
  const response = await fetch(url, { ...options, redirect: 'error' });
  headersObserved.push([options.method ?? 'GET', new URL(url).pathname, response.status]);
  return response;
}
const client = new CindyAuthClient({
  baseUrl: apiOrigin.href.replace(/\/$/, ''), region: 'global', deviceId: randomUUID(),
  clientType: process.env.AUTH_TEST_QR === '1' ? 'desktop' : 'mobile', locale: 'en', capabilities: ['signup_confirmation_v1'], fetch: directFetch,
});
const provider = await client.getProviders();
assert.equal(provider.region, 'global');
assert.equal(provider.email, true);
const discovered = await discoverEmailLogin(email, {
  buildRegion: 'global', discoverOrganization: domain => client.discoverSsoOrg(domain),
  discoverPersonal: address => client.discover(address),
});
assert.equal(discovered.email, email);
assert.equal(discovered.region, 'global');
assert(discovered.methods.some(method => method.type === 'email_code'));
await client.requestCode('email', email);
// The SMTP fixture delivers the code over this private process pipe. Nothing
// reads the code from the service database or from a synthetic HTTP endpoint.
const mailbox = createInterface({ input: process.stdin, terminal: false });
const [code] = await Promise.race([
  (async () => { for await (const line of mailbox) return [line]; throw Error('Test mailbox closed'); })(),
  new Promise((_, reject) => { const t = setTimeout(() => reject(Error('Test SMTP delivery timed out')), 15000); t.unref(); }),
]);
mailbox.close();
assert.match(code, /^\d{6}$/);
const login = await client.verifyCode('email', email, code);
assert.equal(login.status, 'ok');
assert.equal(login.membership.email, email);
const me = await client.getMe(login.accessToken);
assert.equal(me.membership.id, login.membership.id);
assert.equal(me.membership.email, email);

async function chatMe(token) {
  return fetch(new URL('/v1/me', chatOrigin), { headers: { Authorization: `Bearer ${token}` }, redirect: 'error' });
}
const before = await chatMe(login.accessToken);
assert.equal(before.status, 200);
const { actor } = await before.json();
assert.equal(actor.kind, 'human');
assert.equal(typeof actor.id, 'string');
if (process.env.AUTH_TEST_QR === '1') {
  const { verifyQrFlow, verifyDesktopQrFlow } = await import('./upstream_qr.mjs');
  await verifyQrFlow(sdk, client, login, apiOrigin, directFetch);
  if (process.env.AUTH_TEST_WEB_TOKEN && sdk.encodeDesktopQrLoginUrl && sdk.DesktopQrLoginClient) {
    await verifyDesktopQrFlow(sdk, client, process.env.AUTH_TEST_WEB_TOKEN, apiOrigin, directFetch);
  }
}
const refreshed = await client.refresh(login.refreshToken);
assert.equal(refreshed.membership.id, me.membership.id);
assert(refreshed.refreshToken !== login.refreshToken, 'Refresh credential must rotate');
const after = await chatMe(refreshed.accessToken);
assert.equal(after.status, 200);
assert.equal((await after.json()).actor.id, actor.id);
await client.logout(refreshed.accessToken);
await assert.rejects(client.getMe(refreshed.accessToken), error => error instanceof AuthApiError && error.statusCode === 401);
assert.equal((await chatMe(refreshed.accessToken)).status, 401);
await assert.rejects(client.refresh(refreshed.refreshToken), error => error instanceof AuthApiError && error.statusCode === 401);
console.log(JSON.stringify({ result: 'PASS', client: '@cindy/auth-client v0.1.150',
  checks: ['providers', 'organization-to-personal email discovery', 'real SMTP delivery', 'email code verification', 'auth identity',
    'chat bearer', 'refresh rotation', 'same chat actor after refresh', 'logout revokes auth/chat/refresh'],
  authRequests: headersObserved }));
