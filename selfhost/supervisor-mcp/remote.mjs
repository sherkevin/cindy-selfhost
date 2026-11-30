import { readFile } from 'node:fs/promises';
import { isAbsolute, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import express from 'express';
import { createRemoteJWKSet, jwtVerify } from 'jose';
import { StreamableHTTPServerTransport } from '@modelcontextprotocol/sdk/server/streamableHttp.js';
import { getOAuthProtectedResourceMetadataUrl } from '@modelcontextprotocol/sdk/server/auth/router.js';
import { z } from 'zod';
import { READ, REVIEW, WRITE, grantFromFile, projectServer, scopeForTool, serviceOrigin } from './project.mjs';

const scopeNames = [READ, WRITE, REVIEW];
const bindingSchema = z.object({
  subject: z.string().min(1), clientId: z.string().min(1), project: z.string().uuid(),
  scopes: z.array(z.enum(scopeNames)).min(1), grantFile: z.string().refine(isAbsolute),
}).strict();
const settingsSchema = z.object({
  issuer: z.string().url(), jwks: z.string().url(), resource: z.string().url(), chatOrigin: z.string().url(),
  bindings: z.array(bindingSchema).min(1),
}).strict();

function ownedHttps(raw) {
  const url = new URL(raw);
  if (url.protocol !== 'https:' || url.username || url.password || url.search || url.hash)
    throw new Error('Expected a fixed HTTPS URL without credentials, query or fragment.');
  return url;
}

export function remoteApp(settings) {
  const config = settingsSchema.parse(settings);
  const issuer = ownedHttps(config.issuer);
  const jwks = ownedHttps(config.jwks);
  const resource = ownedHttps(config.resource);
  if (resource.pathname !== '/mcp' || issuer.origin !== jwks.origin)
    throw new Error('Use /mcp for the resource and host verification keys on the configured issuer.');
  const origin = serviceOrigin(config.chatOrigin);
  const grants = new Map();
  for (const binding of config.bindings) {
    const id = JSON.stringify([binding.subject, binding.clientId]);
    if (grants.has(id) || !binding.scopes.includes(READ)) throw new Error('Duplicate or unreadable project binding.');
    grants.set(id, binding);
  }
  const getKey = createRemoteJWKSet(jwks, {timeoutDuration: 4000});
  const metadata = getOAuthProtectedResourceMetadataUrl(resource);
  function challenge(res, status, code, scopes) {
    let value = 'Bearer resource_metadata="' + metadata + '", scope="' + scopes.join(' ') + '"';
    if (code) value += ', error="' + code + '"';
    return res.status(status).set('WWW-Authenticate', value).json({error: code || 'authorization_required'});
  }
  const app = express();
  app.disable('x-powered-by');
  app.use((req, res, next) => {
    if (req.headers.host !== resource.host ||
        (req.headers.origin && req.headers.origin !== resource.origin))
      return res.status(403).end();
    res.set('Cache-Control', 'no-store');
    next();
  });
  app.get(new URL(metadata).pathname, (_req, res) => res.json({
    resource: resource.href, authorization_servers: [config.issuer], scopes_supported: scopeNames,
    bearer_methods_supported: ['header'], resource_name: 'Cindy Selfhost project supervisor',
  }));
  app.all('/mcp', async (req, res, next) => {
    const value = /^Bearer ([A-Za-z0-9._-]{1,12288})$/i.exec(req.headers.authorization || '')?.[1];
    if (!value) return challenge(res, 401, '', [READ]);
    let payload;
    try {
      ({payload} = await jwtVerify(value, getKey, {
        issuer: config.issuer, audience: resource.href, typ: 'at+jwt', algorithms: ['RS256','ES256'],
        requiredClaims: ['exp', 'iat', 'jti', 'sub', 'client_id', 'scope'], maxTokenAge: '1h',
      }));
    } catch {
      return challenge(res, 401, 'invalid_token', [READ]);
    }
    if (payload.cnf !== undefined) return challenge(res, 401, 'invalid_token', [READ]);
    const binding = grants.get(JSON.stringify([payload.sub, payload.client_id]));
    if (!binding || typeof payload.scope !== 'string') return res.status(403).json({error: 'project_access_denied'});
    const requested = new Set(payload.scope.split(' '));
    const scopes = new Set(binding.scopes.filter(scope => requested.has(scope)));
    if (!scopes.has(READ)) return challenge(res, 403, 'insufficient_scope', [READ]);
    if (req.method !== 'POST') return res.status(405).set('Allow', 'POST').end();
    res.locals.access = {binding, scopes};
    next();
  });
  app.post('/mcp', express.json({limit: '64kb', inflate: false}), async (req, res) => {
    const {binding, scopes} = res.locals.access;
    const body = req.body;
    if (!body || Array.isArray(body) || typeof body !== 'object') return res.status(400).json({error: 'invalid_request'});
    if (body.method === 'tools/call') {
      const required = scopeForTool(body.params?.name);
      if (!scopes.has(required)) return challenge(res, 403, 'insufficient_scope', [READ, required]);
    }
    let credential;
    try {
      credential = await grantFromFile(binding.grantFile);
    } catch {
      return res.status(503).json({error: 'project_grant_unavailable'});
    }
    const server = projectServer({origin, project: binding.project, credential, scopes, remote: true});
    const transport = new StreamableHTTPServerTransport({sessionIdGenerator: undefined, enableJsonResponse: true});
    res.once('close', () => { void server.close().catch(() => {}); });
    await server.connect(transport);
    await transport.handleRequest(req, res, body);
  });
  app.use((err, _req, res, _next) => {
    if (res.headersSent) return res.end();
    const status = [400,413,415].includes(err.status) ? err.status : 500;
    res.status(status).json({error: 'request_failed'});
  });
  return app;
}

if (process.argv[1] && pathToFileURL(resolve(process.argv[1])).href === import.meta.url) {
  const settings = JSON.parse(await readFile(process.env.CINDY_MCP_CONFIG, 'utf8'));
  const port = z.coerce.number().int().min(1).max(65535).parse(process.env.CINDY_MCP_PORT ?? '3087');
  const app = remoteApp(settings);
  app.listen(port, '127.0.0.1', () => console.log('Project MCP listening on loopback port ' + port));
}
