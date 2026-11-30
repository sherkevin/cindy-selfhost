// Run a trusted upstream checkout's actual endpoint parser against the generated JSON.
import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const [checkout, configDir, mode, ...extra] = process.argv.slice(2);
if (!checkout || !configDir || extra.length || !['dev-file', 'https'].includes(mode)) {
  console.error('Usage: node tools/check_upstream_manifest.mjs CHECKOUT CONFIG_DIR dev-file|https');
  process.exit(2);
}
const parserFile = resolve(checkout, 'packages/maker-shared/src/clientEndpointSchema.ts');
const { parseClientEndpointManifest } = await import(pathToFileURL(parserFile).href);
for (const [region, filename] of [['cn', 'endpoint.json'], ['global', 'endpoint.global.json']]) {
  const raw = await readFile(resolve(configDir, filename), 'utf8');
  const result = parseClientEndpointManifest(raw, { allowHttp: mode === 'dev-file', expectedRegion: region });
  if (!result.ok) {
    console.error(region, result.reason);
    process.exitCode = 1;
  } else {
    console.log(region, mode, 'accepted');
  }
}
