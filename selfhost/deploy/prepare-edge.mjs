// Prepare an isolated, single-region HTTPS entrance for native clients and runners.
import fs from 'node:fs';
import path from 'node:path';
import { isIP } from 'node:net';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import { parseNativeEndpointProfile } from '../../packages/maker-shared/src/nativeEndpointProfile.mjs';

const here = path.dirname(fileURLToPath(import.meta.url));

const { values } = parseArgs({ options: {
  origin: { type: 'string' }, out: { type: 'string' }, region: { type: 'string', default: 'global' },
  bind: { type: 'string', default: '127.0.0.1' }, 'chat-port': { type: 'string', default: '3018' },
  'mcp-port': { type: 'string' }, share: { type: 'boolean', default: false },
} });
const { origin, region, bind } = values;
if (!values.out || !['cn', 'global'].includes(region) || !isIP(bind))
  throw new Error('Supply --origin, --out, a cn/global region and a bind IP address');
const profile = { mode: 'selfhost', cn: origin, global: origin, sharedChatOrigin: origin, useRegionalMirror: false };
parseNativeEndpointProfile(profile);
function port(value) {
  if (!/^[1-9][0-9]{0,4}$/.test(value) || Number(value) > 65535) throw new Error('Invalid local service port');
  return Number(value);
}
const http = port(values['chat-port']);
const mcp = values['mcp-port'] ? port(values['mcp-port']) : null;
const edgePort = Number(new URL(origin).port || 443);
if (http === mcp || edgePort === http || edgePort === mcp) throw new Error('Use distinct local service ports');
const manifest = { schemaVersion: 1, region, cdnBaseUrl: origin + '/' + region,
  authApiBaseUrl: origin + '/' + region + '/auth', chatApiBaseUrl: origin };
if (values.share) manifest.shareBaseUrl = origin;
const sharePaths = values.share ? ' /api/shares /api/chat-invites/* /chat-invite/* /invite-assets/*' : '';
const mcpRoute = mcp ? `
    @supervisor path /mcp /.well-known/oauth-protected-resource/mcp
    handle @supervisor {
        reverse_proxy 127.0.0.1:${mcp}
    }` : '';
const caddy = `{
    admin off
    auto_https off
    persist_config off
    servers {
        protocols h1 h2
    }
}
${origin} {
    bind ${bind}
    tls "{$CINDY_EDGE_CERT_FILE}" "{$CINDY_EDGE_KEY_FILE}"
    handle /${region}/endpoint.json {
        root * ./public
        rewrite * /endpoint.json
        file_server
    }
    redir /device-sign-in /device-sign-in/ 308
    route /device-sign-in/app.mjs {
        header Cache-Control no-store
        header Referrer-Policy no-referrer
        header Content-Security-Policy "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
        header X-Content-Type-Options nosniff
        root * ./public
        rewrite * /device-sign-in-app.mjs
        file_server
    }
    route /device-sign-in/core.mjs {
        header Cache-Control no-store
        header Referrer-Policy no-referrer
        header Content-Security-Policy "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
        header X-Content-Type-Options nosniff
        root * ./public
        rewrite * /device-sign-in-core.mjs
        file_server
    }
    route /device-sign-in/app.css {
        header Cache-Control no-store
        header Referrer-Policy no-referrer
        header Content-Security-Policy "default-src 'none'; style-src 'self'; frame-ancestors 'none'"
        header X-Content-Type-Options nosniff
        root * ./public
        rewrite * /device-sign-in-app.css
        file_server
    }
    route /device-sign-in/ {
        header Cache-Control no-store
        header Referrer-Policy no-referrer
        header Content-Security-Policy "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
        header X-Content-Type-Options nosniff
        root * ./public
        rewrite * /device-sign-in.html
        file_server
    }
    @regionalIdentity path /${region}/auth/api/auth/* /${region}/auth/api/me
    handle @regionalIdentity {
        uri strip_prefix /${region}/auth
        reverse_proxy 127.0.0.1:${http}
    }
    @chat path /v1/* /api/auth/* /api/me /selfhost/media/* /selfhost/v1/runner/* /selfhost/v1/hosts/* /selfhost/v1/projects/*${sharePaths}
    handle @chat {
        reverse_proxy 127.0.0.1:${http}
    }${mcpRoute}
    handle {
        respond 404
    }
}
`;
const dest = path.resolve(values.out);
fs.mkdirSync(dest, { mode: 0o700 });
fs.mkdirSync(path.join(dest, 'public'));
fs.writeFileSync(path.join(dest, 'Caddyfile'), caddy);
for (const [source, target] of [
  ['device-sign-in.html', 'device-sign-in.html'],
  ['device-sign-in-app.mjs', 'device-sign-in-app.mjs'],
  ['device-sign-in-core.mjs', 'device-sign-in-core.mjs'],
  ['device-sign-in-app.css', 'device-sign-in-app.css'],
]) {
  fs.copyFileSync(path.join(here, source), path.join(dest, 'public', target));
}
for (const [name, value] of [['public/endpoint.json', manifest], ['native-endpoint-profile.json', profile]]) {
  fs.writeFileSync(path.join(dest, name), JSON.stringify(value, null, 2) + '\n');
}
console.log('Prepared ' + region + ' for ' + origin + ' in ' + dest);
