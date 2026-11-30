// An isolated OAuth provider, callback and MCP client for the HTTPS integration test.
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import https from 'node:https';
import Provider, {errors} from 'oidc-provider';
import { exportJWK, generateKeyPair, SignJWT } from 'jose';
import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { auth } from '@modelcontextprotocol/sdk/client/auth.js';
import { StreamableHTTPClientTransport } from '@modelcontextprotocol/sdk/client/streamableHttp.js';
import { READ, REVIEW, WRITE } from './project.mjs';
import { remoteApp } from './remote.mjs';

const [certificate, keyFile, chatOrigin, project, grant, otherProject, otherGrant] = process.argv.slice(2);
const tls = {cert: await readFile(certificate), key: await readFile(keyFile)};
const services = [];
async function endpoint(port = 0) {
  const server = https.createServer(tls);
  services.push(server);
  await new Promise((resolve, reject) => {server.once('error', reject); server.listen(port, '127.0.0.1', resolve);});
  return {server, url: 'https://127.0.0.1:' + server.address().port};
}

async function run() {
  assert.equal(new URL(chatOrigin).hostname, '127.0.0.1');
  const external = process.env.CINDY_TEST_ISSUER;
  if (external) assert.equal(new URL(external).hostname, '127.0.0.1');
  const resourceSite = await endpoint(Number(process.env.CINDY_TEST_RESOURCE_PORT || 0));
  const identity = external ? {url: external} : await endpoint();
  const receiver = await endpoint(Number(process.env.CINDY_TEST_CALLBACK_PORT || 0));
  const resource = resourceSite.url + '/mcp', redirect = receiver.url + '/callback';
  const clientId = 'fixture-client', subject = process.env.CINDY_TEST_SUBJECT || 'fixture-supervisor', other = 'fixture-reader';
  const permissions = [READ, WRITE, REVIEW], scope = permissions.join(' ');
  const pair = await generateKeyPair('RS256', {extractable: true});
  const jwk = {...await exportJWK(pair.privateKey), alg: 'RS256', kid: randomUUID(), use: 'sig'};
  if (!external) {
    const provider = new Provider(identity.url, {
    jwks: {keys: [jwk]}, cookies: {keys: [randomUUID()]},
    clients: [{client_id: clientId, token_endpoint_auth_method: 'none', response_types: ['code'],
               redirect_uris: [redirect], grant_types: ['authorization_code']}],
    pkce: {required: () => true},
    features: {devInteractions: {enabled: true}, resourceIndicators: {
      enabled: true, useGrantedResource: () => true,
      getResourceServerInfo(_ctx, value) {
        if (value !== resource) throw new errors.InvalidTarget();
        return {scope, audience: resource, accessTokenFormat: 'jwt', accessTokenTTL: 300,
                jwt: {sign: {alg: 'RS256', kid: jwk.kid}}};
      },
    }},
    findAccount: async (_ctx, id) => id === subject ? {accountId: id, claims: async () => ({sub: id})} : undefined,
    });
    identity.server.on('request', provider.callback());
  }
  const app = remoteApp({
    issuer: identity.url, jwks: identity.url + (external ? '/protocol/openid-connect/certs' : '/jwks'), resource, chatOrigin, bindings: [
      {subject, clientId, project, scopes: permissions, grantFile: grant},
      {subject: other, clientId, project: otherProject, scopes: [READ], grantFile: otherGrant},
    ],
  });
  resourceSite.server.on('request', app);
  const state = randomUUID();
  const code = new Promise((resolve, reject) => {
    receiver.server.on('request', (req, res) => {
      const url = new URL(req.url, receiver.url);
      if (url.pathname !== '/callback') {res.writeHead(404).end(); return;}
      if (url.searchParams.get('state') !== state || !url.searchParams.has('code')) {
        res.writeHead(400).end(); reject(new Error('Invalid authorization callback')); return;
      }
      res.writeHead(200, {'Content-Type':'text/plain', 'Cache-Control':'no-store'}).end('Authorization complete');
      resolve(url.searchParams.get('code'));
    });
  });
  let verifier, tokens;
  const clientInfo = {
    redirectUrl: redirect, state: () => state, clientInformation: () => ({client_id: clientId}),
    clientMetadata: {redirect_uris: [redirect], token_endpoint_auth_method: 'none', scope},
    codeVerifier: () => verifier, saveCodeVerifier: value => {verifier = value;},
    tokens: () => tokens, saveTokens: value => {tokens = value;},
    redirectToAuthorization(url) {
      assert.equal(url.origin, new URL(identity.url).origin);
      assert.equal(url.searchParams.get('code_challenge_method'), 'S256');
      assert.equal(url.searchParams.get('resource'), resource);
      console.log(JSON.stringify({authorize: url.href, subject, browserOrigin: receiver.url}));
    },
  };
  const first = await fetch(resource, {method:'POST'});
  assert.equal(first.status, 401);
  const metadata = new URL(/resource_metadata="([^"]+)"/.exec(first.headers.get('www-authenticate'))[1]);
  assert.equal((await (await fetch(metadata)).json()).resource, resource);
  assert.equal(await auth(clientInfo, {serverUrl: resource, scope, resourceMetadataUrl: metadata}), 'REDIRECT');
  const authorizationCode = await code;
  assert.equal(await auth(clientInfo, {serverUrl: resource, scope, resourceMetadataUrl: metadata, authorizationCode}), 'AUTHORIZED');
  assert(tokens.access_token && !tokens.id_token?.includes(tokens.access_token));
  const client = new Client({name: 'isolated-https-supervisor', version:'1'});
  const transport = new StreamableHTTPClientTransport(new URL(resource), {authProvider: clientInfo});
  await client.connect(transport);
  try {
    assert.equal((await client.listTools()).tools.length, 11);
    const call = async (name, args = {}) => {
      const result = await client.callTool({name, arguments: args});
      assert(!result.isError, name);
      return JSON.parse(result.content[0].text);
    };
    const actors = (await call('list_partners')).items.map(item => item.id);
    const group = await call('create_group', {operationId:randomUUID(), name:'Project HTTPS group', leaderId:actors[0], memberIds:actors});
    const roomId = group.roomId;
    const job = await call('dispatch_task', {operationId:randomUUID(),roomId,targetId:actors[1],text:'Check the demo.'});
    const message = (await call('read_messages',{roomId})).items[0];
    const review = await call('record_review',{roomId,taskId:job.taskId,operationId:randomUUID(),decision:'needs_changes',
                             evidenceMessageId:message.id,note:'Fixture requires a revision.'});
    assert.equal(review.reviewerKind,'service');
    if (external) {
      console.log(JSON.stringify({result:'PASS',transport:'Streamable HTTP over TLS',tools:11,
        browserAuthorization:'S256',issuer:'Keycloak',create:true,dispatch:true,review:true}));
      return;
    }
    const sign = async (overrides = {}, typ = 'at+jwt') => new SignJWT({
      sub:subject, client_id:clientId, scope, iss:identity.url, aud:resource,
      iat:Math.floor(Date.now()/1000), exp:Math.floor(Date.now()/1000)+300, jti:randomUUID(), ...overrides,
    }).setProtectedHeader({alg:'RS256',kid:jwk.kid,typ}).sign(pair.privateKey);
    async function post(token, name, args = {}, extra = {}) {
      const response = await fetch(resource, {method:'POST',headers:{authorization:'Bearer '+token,
        accept:'application/json, text/event-stream','content-type':'application/json', ...extra},
        body:JSON.stringify({jsonrpc:'2.0',id:1,method:'tools/call',params:{name,arguments:args}})});
      return {status:response.status,header:response.headers.get('www-authenticate'), body:await response.json().catch(() => null)};
    }
    for (const claims of [{aud:'another-resource'},{iss:'another-issuer'},{exp:1},{cnf:{jkt:'bound'}}])
      assert.equal((await post(await sign(claims),'list_groups')).status,401);
    assert.equal((await post(await sign({},'JWT'),'list_groups')).status,401);
    assert.equal((await post(await sign({client_id:'unregistered'}),'list_groups')).status,403);
    assert.equal((await post(await sign({sub:'unbound'}),'list_groups')).status,403);
    assert.equal((await post(tokens.access_token,'list_groups',{}, {origin:'https://unexpected.invalid'})).status,403);
    const lesser = await post(await sign({scope:READ}),'dispatch_task');
    assert.equal(lesser.status,403);
    assert(lesser.header.includes(WRITE));
    const otherToken = await sign({sub:other});
    assert.equal((await post(otherToken,'create_group')).status,403);
    const hidden = await post(otherToken,'get_group',{roomId});
    assert(hidden.body.result.isError);
    assert.equal(JSON.parse(hidden.body.result.content[0].text).status,404);
    console.log(JSON.stringify({result:'PASS',transport:'Streamable HTTP over TLS',tools:11,
      browserAuthorization:'S256',issuer:'oidc-provider',create:true,dispatch:true,review:true,
      checks:['invalid audience','issuer','expiry','proof-bound token','token type','client','subject','origin','token scope','binding scope','project isolation']}));
  } finally { await client.close(); }
}
try { await run(); }
finally { for (const service of services) {service.closeAllConnections(); service.close();} }
