// Dependency manifest for the new Host modules, for the release packaging seat.
// Asserts the modules only import Node builtins or files that exist in this tree.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';

const root = path.resolve(path.dirname(new URL(import.meta.url).pathname), '..', '..');
const files = ['apps/host/src/selfhost-web-history.mjs', 'apps/host/src/selfhost-web-import.mjs',
  'apps/host/src/selfhost-web-worktree.mjs'];
const host = fs.readFileSync(path.join(root, 'apps/host/src/selfhost-web.mjs'), 'utf8');
const manifest = { schemaVersion: 1, modules: [], thirdParty: [], hostImports: [] };
for (const relative of files) {
  const absolute = path.join(root, relative);
  assert.ok(fs.existsSync(absolute), relative + ' must exist in the package');
  const source = fs.readFileSync(absolute, 'utf8');
  const imports = [...source.matchAll(/from\s+['"]([^'"]+)['"]/g)].map((match) => match[1]);
  const deps = [];
  for (const specifier of imports) {
    if (specifier.startsWith('node:')) deps.push({ specifier, kind: 'builtin' });
    else if (specifier.startsWith('./') || specifier.startsWith('../')) {
      const target = path.resolve(path.dirname(absolute), specifier);
      assert.ok(fs.existsSync(target), `${relative}: missing local dependency ${specifier}`);
      deps.push({ specifier, kind: 'local', file: path.relative(root, target) });
    } else {
      assert.fail(`${relative}: unexpected third-party import ${specifier}`);
    }
  }
  manifest.modules.push({ file: relative, bytes: source.length, dependencies: deps });
}
for (const relative of files) {
  assert.ok(host.includes("'./" + path.basename(relative) + "'"),
    'apps/host/src/selfhost-web.mjs must import ' + relative);
}
manifest.hostImports = files.map((file) => path.basename(file));
manifest.thirdParty = [];
manifest.note = 'Release packaging must include both module files in the Host runtime package; no npm dependency is added.';
const out = process.env.EVIDENCE_DIR ? path.join(process.env.EVIDENCE_DIR, 't17-module-manifest.json') : null;
if (out) fs.writeFileSync(out, JSON.stringify(manifest, null, 2));
console.log('MODULE-MANIFEST ' + JSON.stringify(manifest));
