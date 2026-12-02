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
];
const DEP_VERSIONS = { ws: '8.21.1', jose: '6.2.3', esbuild: '0.28.1' };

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

async function extractPackages(upstream, commit, destination) {
  const roots = PACKAGES.map((name) => `packages/${name}`);
  const listing = git(upstream, ['ls-tree', '-r', '--name-only', commit, '--', ...roots]);
  const files = listing.split('\n').filter(Boolean);
  if (!files.length) throw new Error('pinned commit did not contain the expected packages');
  for (const file of files) {
    const normal = path.posix.normalize(file);
    if (!PACKAGES.some((name) => normal.startsWith(`packages/${name}/`)) || normal.includes('..')) {
      throw new Error(`unexpected upstream path ${file}`);
    }
    const target = path.join(destination, normal);
    await mkdir(path.dirname(target), { recursive: true });
    await writeFile(target, git(upstream, ['show', `${commit}:${normal}`]));
  }
  return files.length;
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
  return alias;
}

export async function build({ upstream, deps, out, commit = DEFAULT_COMMIT, entries = {}, log = () => {} }) {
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
  const fileCount = await extractPackages(upstream, commit, sourceRoot);
  log(`extracted ${fileCount} files from ${commit}`);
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
  // The smoke entry lives next to the test that uses it; build it when present.
  const here = path.dirname(fileURLToPath(import.meta.url));
  const entries = { smoke: path.resolve(here, '..', 'tests', 'device_preview.mjs') };
  try {
    await readFile(entries.smoke);
  } catch {
    delete entries.smoke;
  }
  const metadata = await build({ ...args, entries, log: (line) => process.stderr.write(line + '\n') });
  process.stdout.write(JSON.stringify(metadata) + '\n');
}
