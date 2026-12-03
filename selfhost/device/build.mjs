/**
 * Build the Aindy device gateway bundle from the pinned upstream source.
 *
 * The gateway reuses the upstream Device Link and Agent-Net relay packages directly;
 * nothing is copied into this repository and no upstream file is modified.  Packages are
 * read from committed Git objects at the pinned commit so a dirty source checkout cannot
 * change what was tested.
 *
 *   node selfhost/device/build.mjs \
 *     --upstream /path/to/cindy \
 *     --deps /path/to/node_modules \
 *     --out /path/for/generated/files
 *
 * `--deps` must contain ws@8.21.1, jose@6.2.3 and esbuild@0.28.1.  Install them outside
 * the repository, for example:
 *
 *   npm install --prefix /tmp/aindy-device-deps --no-package-lock \
 *     ws@8.21.1 jose@6.2.3 esbuild@0.28.1
 */
import { createHash } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { mkdir, readFile, rm, writeFile, copyFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

export const DEFAULT_COMMIT = '49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815';
export const PACKAGES = [
  'device-link-protocol',
  'device-link',
  'device-link-relay',
  'agent-net-protocol',
  'device-link-sharing',
  'agent-net-relay',
  'file-browser-core',
  'remote-file-service',
];
const DEP_VERSIONS = { ws: '8.21.1', jose: '6.2.3', esbuild: '0.28.1', ignore: '7.0.5' };
/**
 * The account directory is a client-side contract.  The discovery smoke runs the
 * pinned client implementation instead of re-spelling its format:
 *  - desktop account preference HTTP client;
 *  - `relayAccountDirectory.ts` parse/merge/serialize helpers;
 *  - `selfHostedRelay.ts` join-link and pair/approval helpers.
 */
const CLIENT_FILES = [
  'apps/desktop/src/main/device-link/relayAccountPreferences.ts',
];
const CLIENT_STUBS = [
  'apps/desktop/src/main/authManager.js',
  'apps/desktop/src/main/clientEndpointsService.js',
  'apps/desktop/src/main/maker-host/outbound-fetch.desktop.js',
];

function parseArgs(argv) {
  const args = {};
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (!arg.startsWith('--')) continue;
    const name = arg.slice(2);
    const value = argv[i + 1];
    if (value === undefined) throw new Error(`missing value for --${name}`);
    args[name] = value;
    i++;
  }
  return args;
}

function git(upstream, args) {
  return execFileSync('git', ['-C', upstream, ...args], { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 });
}

async function extractSources(upstream, commit, destination) {
  const roots = PACKAGES.map((name) => `packages/${name}`);
  const listing = git(upstream, ['ls-tree', '-r', '--name-only', commit, '--', ...roots, ...CLIENT_FILES]);
  const files = listing.split('\n').filter(Boolean);
  if (!files.length) throw new Error('pinned commit did not contain the expected packages');
  for (const file of files) {
    const normal = path.posix.normalize(file);
    const allowed = PACKAGES.some((name) => normal.startsWith(`packages/${name}/`))
      || CLIENT_FILES.includes(normal);
    if (!allowed || normal.includes('..')) throw new Error(`unexpected upstream path ${file}`);
    const target = path.join(destination, normal);
    await mkdir(path.dirname(target), { recursive: true });
    await writeFile(target, git(upstream, ['show', `${commit}:${normal}`]));
  }
  return files.length;
}

async function writeClientStubs(sourceRoot, stubPath) {
  if (!stubPath) return false;
  const source = await readFile(stubPath);
  for (const relative of CLIENT_STUBS) {
    const target = path.join(sourceRoot, relative);
    await mkdir(path.dirname(target), { recursive: true });
    await writeFile(target, source);
  }
  return true;
}

async function aliasesFor(sourceRoot, deps) {
  const alias = {};
  for (const name of PACKAGES) {
    const packageDir = path.join(sourceRoot, 'packages', name);
    const manifest = JSON.parse(await readFile(path.join(packageDir, 'package.json'), 'utf8'));
    const exports = manifest.exports && typeof manifest.exports === 'object' ? manifest.exports : { '.': manifest.main };
    for (const [subpath, target] of Object.entries(exports)) {
      if (typeof target !== 'string') continue;
      alias[subpath === '.' ? manifest.name : `${manifest.name}${subpath.slice(1)}`] = path.join(packageDir, target);
    }
  }
  alias.ws = path.join(deps, 'ws', 'index.js');
  alias.jose = path.join(deps, 'jose', 'dist', 'webapi', 'index.js');
  alias.ignore = path.join(deps, 'ignore', 'index.js');
  // Test-only fixture names for pinned client modules that upstream does not export.
  alias['fixture-desktop-preferences'] = path.join(sourceRoot, CLIENT_FILES[0]);
  alias['fixture-relay-directory'] = path.join(sourceRoot, 'packages/device-link/src/relayAccountDirectory.ts');
  alias['fixture-self-hosted-relay'] = path.join(sourceRoot, 'packages/device-link/src/selfHostedRelay.ts');
  return alias;
}

export async function build({ upstream, deps, out, commit = DEFAULT_COMMIT, entries = {}, stub, log = () => {} }) {
  upstream = path.resolve(upstream);
  deps = path.resolve(deps);
  out = path.resolve(out);
  for (const [name, version] of Object.entries(DEP_VERSIONS)) {
    const manifest = JSON.parse(await readFile(path.join(deps, name, 'package.json'), 'utf8'));
    if (manifest.version !== version) throw new Error(`expected ${name}@${version}, found ${manifest.version}`);
  }
  git(upstream, ['merge-base', '--is-ancestor', commit, 'HEAD']);
  const sourceRoot = path.join(out, '.upstream');
  await rm(sourceRoot, { recursive: true, force: true });
  await mkdir(sourceRoot, { recursive: true });
  const fileCount = await extractSources(upstream, commit, sourceRoot);
  const stubbed = await writeClientStubs(sourceRoot, stub);
  log(`extracted ${fileCount} files from ${commit}${stubbed ? ' (with test client stubs)' : ''}`);
  const esbuild = await import(pathToFileURL(path.join(deps, 'esbuild', 'lib', 'main.js')));
  const alias = await aliasesFor(sourceRoot, deps);
  const outputs = [];
  const here = path.dirname(fileURLToPath(import.meta.url));
  const allEntries = { gateway: path.join(here, 'gateway.mjs'), ...entries };
  for (const [name, entry] of Object.entries(allEntries)) {
    const outfile = path.join(out, `${name}.mjs`);
    await esbuild.build({
      entryPoints: [entry],
      bundle: true,
      platform: 'node',
      target: 'node20',
      format: 'esm',
      outfile,
      logLevel: 'warning',
      alias,
      external: ['bufferutil', 'utf-8-validate'],
      legalComments: 'none',
      // ws is CommonJS and calls require() from inside the ESM bundle.
      banner: {
        js: "import { createRequire as __aindyCreateRequire } from 'node:module'; const require = __aindyCreateRequire(import.meta.url);",
      },
    });
    const sha256 = createHash('sha256').update(await readFile(outfile)).digest('hex');
    outputs.push({ name, file: path.basename(outfile), bytes: (await readFile(outfile)).length, sha256 });
    log(`bundled ${name} -> ${outfile} (${outputs.at(-1).bytes} bytes, sha256 ${sha256})`);
  }
  for (const page of ['file-browser.html', 'file-host.html']) {
    try {
      await copyFile(path.join(here, page), path.join(out, page));
    } catch (error) {
      if (error?.code !== 'ENOENT') throw error;
    }
  }
  const metadata = {
    upstreamCommit: commit,
    packages: PACKAGES,
    dependencies: DEP_VERSIONS,
    builtAt: new Date().toISOString(),
    outputs,
  };
  await writeFile(path.join(out, 'build.json'), JSON.stringify(metadata, null, 2) + '\n');
  return metadata;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const args = parseArgs(process.argv.slice(2));
  if (!args.upstream || !args.deps || !args.out) {
    process.stderr.write('usage: build.mjs --upstream <cindy checkout> --deps <node_modules> --out <directory>\n');
    process.exit(2);
  }
  // The smokes live next to the tests that use them; build those present.
  const here = path.dirname(fileURLToPath(import.meta.url));
  const entries = {
    worker: path.resolve(here, 'worker.mjs'),
    'file-cli': path.resolve(here, 'file-cli.mjs'),
    'file-web': path.resolve(here, 'file-web.mjs'),
    smoke: path.resolve(here, '..', 'tests', 'device_preview.mjs'),
    discovery: path.resolve(here, '..', 'tests', 'device_preview_discovery.mjs'),
  };
  for (const [name, entry] of Object.entries(entries)) {
    try {
      await readFile(entry);
    } catch {
      delete entries[name];
    }
  }
  const stub = path.resolve(here, '..', 'tests', 'device_preview_preferences_stub.mjs');
  let stubPath;
  try {
    await readFile(stub);
    stubPath = stub;
  } catch {
    stubPath = undefined;
  }
  const metadata = await build({ ...args, entries, stub: stubPath, log: (line) => process.stderr.write(line + '\n') });
  process.stdout.write(JSON.stringify(metadata) + '\n');
}
