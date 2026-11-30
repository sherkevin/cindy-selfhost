// Run the real native discovery code against the generated Caddy site with its own TLS root.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { execFileSync } from 'node:child_process';

const [origin, dir, esbuild] = process.argv.slice(2);
const repo = fileURLToPath(new URL('../../', import.meta.url));
for (const name of ['clientEndpointResilience.ts', 'clientEndpointSchema.ts', 'clientEndpointOrigins.ts',
  'clientNativeProfile.ts', 'nativeEndpointProfile.mjs']) {
  const relative = path.join('packages/maker-shared/src', name);
  fs.mkdirSync(path.dirname(path.join(dir, relative)), { recursive: true });
  fs.copyFileSync(path.join(repo, relative), path.join(dir, relative));
}
const config = path.join(dir, 'config');
fs.mkdirSync(config);
fs.copyFileSync(path.join(dir, 'site/native-endpoint-profile.json'), path.join(config, 'native-endpoint-profile.json'));
for (const name of ['endpoint.json','endpoint.global.json','endpoint-manifest-mirrors.json']) {
  fs.copyFileSync(path.join(repo, 'config', name), path.join(config, name));
}
const module = path.join(dir, 'resolver.mjs');
execFileSync(esbuild, [path.join(dir, 'packages/maker-shared/src/clientEndpointResilience.ts'), '--bundle',
  '--platform=node', '--format=esm', '--log-level=warning', '--outfile=' + module]);
const { resolveResilientEndpointManifest } = await import(pathToFileURL(module));
const sourceUrl = origin + '/global/endpoint.json';
let calls = 0;
const result = await resolveResilientEndpointManifest({ region: 'global', sourceUrl, fetchText: async url => {
  assert.equal(url, sourceUrl);
  calls++;
  const response = await fetch(url, { redirect: 'error' });
  assert.equal(response.status, 200);
  return { ok: true, text: await response.text() };
} });
assert.equal(result.ok, true, result.reason);
assert.equal(result.source, 'network');
assert.equal(result.parsed.endpoints.authApiBaseUrl, origin + '/global/auth');
assert.equal(result.parsed.endpoints.chatApiBaseUrl, origin);
assert.equal(calls, 1);
console.log(JSON.stringify({ result: 'PASS', nativeDiscovery: result.source, manifestRequests: calls }));
