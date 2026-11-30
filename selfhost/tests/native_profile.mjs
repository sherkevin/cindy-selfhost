// Build and run the actual regional resolver and both platform adapters on Node.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import { createRequire } from 'node:module';
import os from 'node:os';
import path from 'node:path';
import { after, test } from 'node:test';
import { fileURLToPath, pathToFileURL } from 'node:url';

const require = createRequire(import.meta.url);
const esbuild = require(process.env.ESBUILD_MODULE || 'esbuild');
const root = fileURLToPath(new URL('../../', import.meta.url));
const vitePackage = require.resolve('vite/package.json', { paths: [
  path.join(root, 'apps/desktop'), path.dirname(require.resolve(process.env.ESBUILD_MODULE || 'esbuild')),
] });
const scratch = fs.mkdtempSync(path.join(os.tmpdir(), 'cindy-native-profile-'));
after(() => fs.rmSync(scratch, { recursive: true, force: true }));
const profile = { mode: 'selfhost', cn: 'https://cn.example:8443', global: 'https://world.example',
  sharedChatOrigin: 'https://chat.example:8443', useRegionalMirror: true };
const inputs = [
  'config/endpoint.json', 'config/endpoint.global.json', 'config/endpoint-manifest-mirrors.json',
  'packages/maker-shared/src/nativeEndpointProfile.mjs', 'packages/maker-shared/src/clientNativeProfile.ts',
  'packages/maker-shared/src/clientEndpointSchema.ts', 'packages/maker-shared/src/clientEndpointOrigins.ts',
  'packages/maker-shared/src/clientEndpointResilience.ts', 'packages/maker-shared/src/clientEndpoints.ts',
  'apps/desktop/src/main/endpointManifestLoader.ts', 'apps/desktop/src/main/endpointManifestCache.ts',
  'apps/mobile/src/config/endpointManifestLoader.ts', 'apps/mobile/app.config.js', 'apps/mobile/app.json',
  'scripts/shared/client-endpoint-build-env.cjs', 'scripts/shared/client-endpoint-build-env.mjs',
];
async function bundle(name, config, bundledCn) {
  const dir = path.join(scratch, name);
  for (const file of inputs) {
    const dest = path.join(dir, file);
    fs.mkdirSync(path.dirname(dest), { recursive: true });
    fs.copyFileSync(path.join(root, file), dest);
  }
  fs.writeFileSync(path.join(dir, 'config/native-endpoint-profile.json'), JSON.stringify(config));
  if (bundledCn) fs.writeFileSync(path.join(dir, 'config/endpoint.json'), JSON.stringify(bundledCn));
  const makeShim = (key, contents) => ({ name: key, setup(build) {
    build.onResolve({ filter: new RegExp('^' + key + '$') }, () => ({ path: key, namespace: 'test' }));
    build.onLoad({ filter: /.*/, namespace: 'test' }, args => args.path === key ? { contents, loader: 'js' } : null);
  }});
  const output = path.join(dir, 'loaders.cjs');
  await esbuild.build({
    stdin: { contents: [
      "export * from './packages/maker-shared/src/clientEndpoints.ts';",
      "export * from './apps/desktop/src/main/endpointManifestLoader.ts';",
      "export * from './apps/mobile/src/config/endpointManifestLoader.ts';",
    ].join('\n'), resolveDir: dir },
    bundle: true, platform: 'node', format: 'cjs', outfile: output,
    alias: { '@cindy/maker-shared/client-endpoints': path.join(dir, 'packages/maker-shared/src/clientEndpoints.ts') },
    plugins: [
      makeShim('@react-native-async-storage/async-storage', 'const m=new Map;export default {getItem:k=>m.get(k),setItem:(k,v)=>m.set(k,v)}'),
      makeShim('expo/fetch', 'export const fetch=(...args)=>globalThis.testExpoFetch(...args)'),
    ],
  });
  return { dir, ...require(output) };
}

const manifest = { schemaVersion: 1, region: 'cn',
  authApiBaseUrl: profile.cn + '/auth', chatApiBaseUrl: profile.sharedChatOrigin,
  slackHookWsUrl: 'wss://cn.example:8443/hooks', cdnBaseUrl: profile.cn + '/cn' };
const cnBase = profile.cn + '/cn';
const sourceUrl = cnBase + '/endpoint.json';
const mirror = profile.cn + '/mirror/cn/endpoint.json';
const offline = async () => ({ ok: false, detail: 'offline' });
const body = value => ({ ok: true, text: JSON.stringify(value) });
const cache = value => ({ sourceUrl, savedAt: new Date().toISOString(), manifestText: JSON.stringify(value) });
const own = await bundle('own', profile);
const defaults = await bundle('default', { mode: 'upstream' });
const shared = await bundle('shared', { ...profile, global: profile.cn });
const baked = await bundle('baked', profile, manifest);
const resolveOwn = (overrides = {}) => own.resolveResilientEndpointManifest({
  region: 'cn', sourceUrl, fetchText: async () => body(manifest), ...overrides,
});

test('actual Vite main config embeds the self-hosted pair despite leftover runner overrides', async () => {
  const desktop = path.join(own.dir, 'apps/desktop');
  const vite = pathToFileURL(path.join(path.dirname(vitePackage), 'dist/node/index.js')).href;
  // Strip TS types, keeping the real config location and its CJS/ESM build helpers.
  for (const name of ['cindy-runtime-source','vite.main.config']) {
    const source = fs.readFileSync(path.join(root,'apps/desktop',name + '.ts'),'utf8')
      .replace("from 'vite';", 'from ' + JSON.stringify(vite) + ';')
      .replace("from './cindy-runtime-source';", "from './cindy-runtime-source.mjs';");
    const transformed = await esbuild.transform(source,{loader:'ts',format:'esm'});
    fs.writeFileSync(path.join(desktop,name + '.mjs'),transformed.code);
  }
  const url = pathToFileURL(path.join(desktop,'vite.main.config.mjs')).href;
  for (const region of ['cn','global']) {
    const peer = region === 'cn' ? 'global' : 'cn';
    const output = execFileSync(process.execPath,['--input-type=module','-e',
      'const {default: config}=await import(process.argv[1]);const {define}=config({mode:"production"});console.log(JSON.stringify([define["import.meta.env.VITE_ENDPOINT_MANIFEST_BASE_URL"],define["import.meta.env.VITE_ENDPOINT_MANIFEST_PEER_BASE_URL"]]));',url],
      {cwd:own.dir, encoding:'utf8',env:{PATH:process.env.PATH, SystemRoot:process.env.SystemRoot || '',
        CINDY_AUTH_REGION:region, VITE_ENDPOINT_MANIFEST_BASE_URL:'https://untrusted.invalid',
        VITE_ENDPOINT_MANIFEST_PEER_BASE_URL:'https://untrusted.invalid'}});
    assert.deepEqual(JSON.parse(output).map(JSON.parse), [profile[region]+'/'+region,profile[peer]+'/'+peer]);
  }
});

test('desktop build env, Expo config, mobile bundle and peer select exact regional paths', async () => {
  const envHelper = await import(pathToFileURL(path.join(own.dir, 'scripts/shared/client-endpoint-build-env.mjs')));
  for (const region of ['cn', 'global']) {
    const base = profile[region] + '/' + region;
    const peer = region === 'cn' ? profile.global + '/global' : cnBase;
    const desktop = envHelper.desktopClientBuildEnv({ authRegion: region });
    assert.equal(desktop.VITE_ENDPOINT_MANIFEST_BASE_URL, base);
    assert.equal(desktop.VITE_ENDPOINT_MANIFEST_PEER_BASE_URL, peer);
    const mobile = envHelper.mobileClientBundleProcessEnv({ authRegion: region, baseEnv: {} });
    assert.equal(mobile.EXPO_PUBLIC_ENDPOINT_MANIFEST_PEER_BASE_URL, peer);
    assert.equal(mobile.EXPO_PUBLIC_ENDPOINT_MANIFEST_BASE_URL, base);
    const app = path.join(own.dir, 'apps/mobile/app.config.js');
    const configured = execFileSync(process.execPath, ['-e',
      'require(process.argv[1])(); console.log(JSON.stringify([process.env.EXPO_PUBLIC_ENDPOINT_MANIFEST_BASE_URL,process.env.EXPO_PUBLIC_ENDPOINT_MANIFEST_PEER_BASE_URL]))', app],
      { encoding: 'utf8', env: { PATH: process.env.PATH, SystemRoot: process.env.SystemRoot || '',
        EXPO_PUBLIC_CINDY_AUTH_REGION: region, EXPO_PUBLIC_ENDPOINT_MANIFEST_BASE_URL: 'https://untrusted.invalid',
        EXPO_PUBLIC_ENDPOINT_MANIFEST_PEER_BASE_URL: 'https://untrusted.invalid' } });
    assert.deepEqual(JSON.parse(configured), [base, peer]);
  }
  assert.throws(() => envHelper.mobileClientBundleEnv({ authRegion: 'dev' }));
});
test('invalid profile values stop the build', () => {
  const {parseNativeEndpointProfile} = require(path.join(own.dir, 'packages/maker-shared/src/nativeEndpointProfile.mjs'));
  for (const bad of ['http://cn.example', 'https://cn.example/a', 'https://cn.example:444?x',
    'https://cn.example/#x', 'https://test@cn.example', 'https://auth.cindy.app', 'https://cindy.cn',
    'https://auth.cindy.cn', 'https://*.example', 'https://cn.example:0'])
    assert.throws(() => parseNativeEndpointProfile({ ...profile, cn: bad }));
  assert.throws(() => parseNativeEndpointProfile({ mode: 'upstrem' }));
  assert.throws(() => parseNativeEndpointProfile({ ...profile, extra: true }));
});
test('primary is pinned before transport, rejects incorrect realms, credentials, schemes and origins', async () => {
  assert.equal((await resolveOwn()).source, 'network');
  let calls = 0;
  for (const url of ['https://auth.cindy.app/endpoint.json', profile.global + '/global/endpoint.json',
    profile.cn + '/other/endpoint.json', 'https://cn.example/cn/endpoint.json']) {
    const got = await resolveOwn({ sourceUrl: url, fetchText: () => { calls++; return offline(); } });
    assert.equal(got.ok, false);
  }
  assert.equal(calls, 0);
  for (const edit of [{region: undefined}, {region: 'global'}, {authApiBaseUrl: profile.global},
    {authApiBaseUrl: 'https://cn.example/auth'}, {authApiBaseUrl: 'https://cn.example.invalid:8443/auth'},
    {authApiBaseUrl: 'https://auth.cindy.app'}, {authApiBaseUrl: 'http://cn.example:8443'},
    {authApiBaseUrl: 'https://test@cn.example:8443'}, {chatApiBaseUrl: profile.global},
    {slackHookWsUrl: 'wss://chat.example:8443'}, {slackHookWsUrl: 'ws://cn.example:8443'},
    {slackHookWsUrl: 'wss://cn.example'}]) {
    const got = await resolveOwn({ fetchText: async () => body({...manifest, ...edit}), readCache: () => cache(manifest) });
    assert.equal(got.ok, false, JSON.stringify(edit));
  }
});
test('shared regional origin requires separate realm prefixes; only chat may use the explicit shared origin', async () => {
  const run = edit => shared.resolveResilientEndpointManifest({ region: 'cn', sourceUrl,
    fetchText: async () => body({schemaVersion: 1, region:'cn', authApiBaseUrl:cnBase + '/auth', ...edit}) });
  assert.equal((await run({chatApiBaseUrl:profile.sharedChatOrigin})).ok, true);
  assert.equal((await run({shareBaseUrl:profile.cn})).ok, true);
  assert.equal((await run({shareBaseUrl:profile.sharedChatOrigin})).ok, false);
  assert.equal((await run({shareBaseUrl:profile.cn + '/cn/share'})).ok, false);
  for (const path of ['/global/auth','/cn-other/auth','/cn/%2e%2e/global','/auth','/cn//auth'])
    assert.equal((await run({authApiBaseUrl:profile.cn + path})).ok, false);
});
test('only the configured mirror is fetched; invalid mirror content cannot become authoritative', async () => {
  const seen = [];
  const got = await resolveOwn({ fetchText: async url => {
    seen.push(url); return url === mirror ? body(manifest) : offline();
  }});
  assert.equal(got.source, 'mirror');
  assert.deepEqual(seen, [sourceUrl, mirror]);
  const injected = [];
  assert.equal((await resolveOwn({ mirrorUrls: ['https://raw.githubusercontent.com/makecindy/cindy/main/config/endpoint.json'],
    fetchText: async url => { injected.push(url); return offline(); } })).ok, false);
  assert.deepEqual(injected,[sourceUrl]);
  assert.equal((await resolveOwn({ fetchText: async url => url === mirror
    ? body({...manifest, authApiBaseUrl:'https://auth.cindy.app'}) : offline() })).ok,false);
});
test('offline cache and bundled fallbacks use the same trust and region checks', async () => {
  assert.equal((await resolveOwn({fetchText:offline, readCache:()=>cache(manifest)})).source, 'cache');
  assert.equal((await resolveOwn({fetchText:offline, readCache:()=>({...cache(manifest), sourceUrl:'https://other.invalid'})})).ok,false);
  const foreign = {...manifest,chatApiBaseUrl:'https://chat.cindy.app'};
  assert.equal((await resolveOwn({fetchText:offline, readCache:()=>cache(foreign),bundledText:JSON.stringify(foreign)})).ok,false);
  assert.equal((await resolveOwn({fetchText:offline})).ok,false);
  assert.equal((await baked.resolveResilientEndpointManifest({region:'cn',sourceUrl,fetchText:offline})).source,'bundled');
  assert.equal(own.getOfficialAgentNetPeerBase('https://cn.example:8443'),null);
});
test('actual desktop and mobile loaders persist accepted snapshots and reload after transport loss', async () => {
  const disk = path.join(own.dir, 'user-data');
  const fetchGood = async () => body(manifest);
  assert.equal((await own.resolveDesktopEndpointManifest(disk,'cn',cnBase,fetchGood)).source,'network');
  assert.equal((await own.resolveDesktopEndpointManifest(disk,'cn',cnBase,offline)).source,'cache');
  assert.equal((await own.resolveMobileEndpointManifest('cn',cnBase,{fetchText:fetchGood})).source,'network');
  assert.equal((await own.resolveMobileEndpointManifest('cn',cnBase,{fetchText:offline})).source,'cache');
  let request;
  globalThis.testExpoFetch = async (url, options) => { request = {url,options}; return {ok:false,status:302}; };
  try {
    assert.deepEqual(await own.fetchMobileEndpointManifest(sourceUrl,100), {ok:false,detail:'http-302'});
    assert.equal(request.options.redirect,'manual');
    assert.equal(request.options.credentials,'omit');
  } finally { delete globalThis.testExpoFetch; }
});
test('upstream profile keeps its official mirrors and regional offline anchors', async () => {
  const official = JSON.parse(fs.readFileSync(path.join(defaults.dir,'config/endpoint.json'),'utf8'));
  const source = official.cdnBaseUrl + '/endpoint.json';
  assert.ok(defaults.getEndpointManifestMirrors('cn', source)[0].startsWith('https://raw.githubusercontent.com/'));
  assert.equal((await defaults.resolveResilientEndpointManifest({region:'cn',sourceUrl:source,fetchText:offline})).source,'bundled');
  assert.equal(defaults.parseTrustedEndpointSnapshot(JSON.stringify(manifest),'cn'),null);
});
