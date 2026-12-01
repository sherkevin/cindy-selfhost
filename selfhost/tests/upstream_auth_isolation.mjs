// All tokens and OTPs remain inside this isolated, loopback-only test.
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { createRequire } from 'node:module';
import { createInterface } from 'node:readline/promises';
const { CindyAuthClient, AuthApiError } = createRequire(import.meta.url)(process.argv[2]);
const api = new URL(process.env.AUTH_TEST_API);
assert.equal(api.protocol, 'https:');
assert.equal(api.hostname, '127.0.0.1');
const requests = [];
async function tracked(url, options = {}) {
  assert.equal(new URL(url).origin, api.origin);
  const result = await fetch(url, { ...options, redirect: 'error' });
  requests.push([options.method ?? 'GET', result.status]);
  return result;
}
const makeClient = clientType => new CindyAuthClient({
  baseUrl: api.href.replace(/\/$/, ''), region: 'global', deviceId: randomUUID(), clientType,
  locale: 'en', capabilities: ['signup_confirmation_v1'], fetch: tracked,
});
const a = makeClient('desktop'), b = makeClient('mobile');
const input = createInterface({input: process.stdin, terminal: false});
const lines = input[Symbol.asyncIterator]();
async function login(client, email) {
  await client.requestCode('email', email);
  const {value: code, done} = await lines.next();
  assert(!done && /^\d{6}$/.test(code), 'Expected SMTP-delivered code');
  const result = await client.verifyCode('email', email, code);
  assert.equal(result.status, 'ok');
  assert.equal(result.membership.email, email);
  return result;
}
async function chat(token, path, method='GET', body, status=200) {
  const result = await tracked(new URL('/v1'+path, api), {method, headers:{Authorization:'Bearer '+token,
    ...(body ? {'Content-Type':'application/json'} : {})}, ...(body ? {body:JSON.stringify(body)} : {})});
  assert.equal(result.status, status, `${method} ${path.replace(/[a-f0-9-]{36}/g,'<room>')}`);
  return result.json();
}
const rejects401 = promise => assert.rejects(promise, e => e instanceof AuthApiError && e.statusCode === 401);
const first = await login(a, process.env.AUTH_TEST_EMAIL_A);
const second = await login(b, process.env.AUTH_TEST_EMAIL_B);
input.close();
assert.notEqual(first.membership.id, second.membership.id);
const actorA = (await chat(first.accessToken,'/me')).actor.id;
const actorB = (await chat(second.accessToken,'/me')).actor.id;
assert.notEqual(actorA, actorB);
const room = async (token, name) => (await chat(token,'/conversations','POST',{
  operationId:randomUUID(), kind:'group', name, participants:[]
})).id;
const roomA = await room(first.accessToken,'Fixture A');
const roomB = await room(second.accessToken,'Fixture B');
assert.notEqual(roomA, roomB);
const post = (token, id, text) => chat(token,`/conversations/${id}/messages`,'POST',{
  operationId:randomUUID(), content:[{type:'text',text}], mentions:[]
});
const messageA = await post(first.accessToken,roomA,'isolated A');
const messageB = await post(second.accessToken,roomB,'isolated B');
async function verifyIsolation(tokenA, tokenB) {
  for (const [token, own, foreign, message] of [[tokenA,roomA,roomB,messageA],[tokenB,roomB,roomA,messageB]]) {
    const groups = await chat(token,'/conversations');
    assert.deepEqual(groups.map(g => g.id),[own]);
    const history = await chat(token,`/conversations/${own}/messages`);
    assert.deepEqual(history.map(m=>m.id),[message.id]);
    for (const resource of ['snapshot','members','messages']) {
      await chat(token,`/conversations/${foreign}/${resource}`,'GET',undefined,403);
    }
    await chat(token,`/conversations/${foreign}/messages`,'POST',{
      operationId:randomUUID(),content:[{type:'text',text:'must be rejected'}],mentions:[]},403);
  }
}
await verifyIsolation(first.accessToken,second.accessToken);
const renewed = await a.refresh(first.refreshToken);
assert.equal(renewed.membership.id,first.membership.id);
assert.notEqual(renewed.accessToken,first.accessToken);
assert.notEqual(renewed.refreshToken,first.refreshToken);
await rejects401(a.refresh(first.refreshToken));
await rejects401(a.getMe(first.accessToken));
await chat(first.accessToken,'/me','GET',undefined,401);
assert.equal((await a.getMe(renewed.accessToken)).membership.id,first.membership.id);
await verifyIsolation(renewed.accessToken,second.accessToken);
await a.logout(renewed.accessToken);
await rejects401(a.getMe(renewed.accessToken));
await rejects401(a.refresh(renewed.refreshToken));
await chat(renewed.accessToken,'/me','GET',undefined,401);
assert.equal((await b.getMe(second.accessToken)).membership.id,second.membership.id);
assert.equal((await chat(second.accessToken,'/me')).actor.id,actorB);
const bRenewed = await b.refresh(second.refreshToken);
assert.equal(bRenewed.membership.id,second.membership.id);
assert.equal((await chat(bRenewed.accessToken,`/conversations/${roomB}/messages`))[0].id,messageB.id);
await chat(bRenewed.accessToken,`/conversations/${roomA}/messages`,'GET',undefined,403);
await b.logout(bRenewed.accessToken);
await rejects401(b.getMe(bRenewed.accessToken));
await rejects401(b.refresh(bRenewed.refreshToken));
await chat(bRenewed.accessToken,'/me','GET',undefined,401);
const statusCounts = {};
for (const [,status] of requests) statusCounts[status]=(statusCounts[status]??0)+1;
console.log(JSON.stringify({result:'PASS',upstream:'v0.1.150',accounts:2,clientInstances:2,rooms:2,
  smtpDeliveries:2,httpRequests:requests.length,statusCounts,
  checks:['distinct identities','room and history isolation before and after refresh','cross-account reads and writes rejected',
  'refresh rotation invalidates old credentials','logout revokes access and refresh','other account unaffected by logout'],
  scope:'unmodified original auth SDK, loopback SMTP, HTTPS, SQLite; no graphical clients or real accounts'}));
