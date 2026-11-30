// Offline tests run shipped configuration and TypeScript source with explicit platform substitutes.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { EventEmitter } from 'node:events';
import fs from 'node:fs';
import { createRequire } from 'node:module';
import os from 'node:os';
import path from 'node:path';
import { test, after } from 'node:test';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('../../', import.meta.url));
const require = createRequire(import.meta.url);
const compiler = require(process.env.ESBUILD_MODULE || 'esbuild');
const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'cindy-native-egress-'));
after(() => fs.rmSync(temp, { recursive: true, force: true }));
const own = { mode: 'selfhost', cn: 'https://cn.example:8443', global: 'https://world.example', sharedChatOrigin:null, useRegionalMirror:false };
const log = { info() {}, warn() {}, error() {}, debug() {} };
const deny = () => { throw new Error('Unexpected platform, SDK or transport call'); };
const upstreamTarget = JSON.stringify({region:'cn',project:'example',logstore:'client',endpointHost:'cn-example.log.aliyuncs.com'});

// All relative/non-core imports use the transports supplied by each test. No socket is opened.
function runSource(relative, mocks = {}, { profile = own, runtime = process, defaultMock = {} } = {}) {
  const file = path.join(root, relative);
  const source = fs.readFileSync(file, 'utf8');
  const result = compiler.transformSync(source, { loader: relative.endsWith('.ts') ? 'ts' : 'js',
    format: 'cjs', target: 'node20', sourcefile: relative });
  const module = { exports: {} };
  function load(id) {
    if (Object.hasOwn(mocks, id)) return mocks[id];
    if (id.startsWith('node:')) return require(id);
    if (id === '@cindy/maker-shared/client-endpoints') return { nativeEndpointProfile: profile };
    return defaultMock;
  }
  new Function('require', 'module', 'exports', 'process', '__dirname', result.code)(
    load, module, module.exports, runtime, path.dirname(file));
  return module.exports;
}

function expoConfig(profile, region, oldBridge = false) {
  const fixture = fs.mkdtempSync(path.join(temp, 'expo-'));
  for (const file of ['apps/mobile/app.config.js','apps/mobile/app.json','config/endpoint.json',
    'config/endpoint.global.json','scripts/shared/client-endpoint-build-env.cjs',
    'packages/maker-shared/src/nativeEndpointProfile.mjs']) {
    const target = path.join(fixture, file);
    fs.mkdirSync(path.dirname(target), { recursive: true });
    fs.copyFileSync(path.join(root, file), target);
  }
  const regions = {};
  for (const key of ['cn', 'global']) regions[key] = { iosBundleId:'test.'+key, androidPackage:'test.'+key };
  fs.mkdirSync(path.join(fixture, 'apps/mobile/scripts'));
  fs.writeFileSync(path.join(fixture, 'apps/mobile/scripts/self-host-regions.json'), JSON.stringify(regions));
  fs.writeFileSync(path.join(fixture, 'config/native-endpoint-profile.json'), JSON.stringify(profile));
  const entry = [
    "const c=require('./apps/mobile/app.json').expo;",
    "c.updates={ codeSigningCertificate:'./operator-cert.pem', requestHeaders:{'expo-channel-name':'stale'} };",
    "process.stdout.write(JSON.stringify(require('./apps/mobile/app.config.js')({config:c})));",
  ].join('');
  return JSON.parse(execFileSync(process.execPath, ['-e', entry], { cwd: fixture, encoding:'utf8',
    env: { PATH:process.env.PATH, SystemRoot:process.env.SystemRoot || '', EXPO_PUBLIC_CINDY_AUTH_REGION:region,
      EAS_OWNER:'stale', EAS_PROJECT_ID:'stale-project', CINDY_ANDROID_GOOGLE_SERVICES_FILE:'stale.json',
      EXPO_PUBLIC_XDT_OTA_SELFHOST:oldBridge ? '1' : '0', CINDY_MOBILE_UPDATES_URL:'https://stale.invalid' } }));
}

test('Expo native update origin and signing survive CN/Global plus legacy and EAS build variables', () => {
  for (const region of ['cn','global']) for (const oldBridge of [false,true]) {
    const app = expoConfig(own, region, oldBridge);
    assert.equal(app.updates.url, own[region] + '/' + region + '/updates/manifest');
    assert.equal(app.updates.enabled, true);
    assert.equal(app.updates.checkAutomatically, 'ON_LOAD');
    assert.equal(app.updates.disableAntiBrickingMeasures, false);
    assert.equal(app.updates.codeSigningCertificate, './operator-cert.pem');
    assert.equal(app.updates.requestHeaders, undefined);
    assert.equal(app.extra.eas, undefined);
    assert.equal(app.owner, undefined);
    assert.equal(app.android.googleServicesFile, undefined);
    assert.equal(app.ios.infoPlist.FirebaseMessagingAutoInitEnabled, false);
    assert.equal(app.ios.infoPlist.FIREBASE_ANALYTICS_COLLECTION_ENABLED, false);
    assert.ok(app.plugins.includes('./plugins/with-native-profile-notification-policy'));
    assert.equal(app.extra.cindy.tapdb, undefined);
  }
  const original = expoConfig({mode:'upstream'}, 'global');
  assert.equal(original.updates.url, 'https://u.expo.dev/stale-project');
  assert.equal(original.android.googleServicesFile, 'stale.json');
  assert.ok(!original.plugins.includes('./plugins/with-native-profile-notification-policy'));
});

test('Android config plugin applies both native Firebase init flags before startup', () => {
  const app = {};
  const plugin = runSource('apps/mobile/plugins/with-native-profile-notification-policy.js', {
    'expo/config-plugins': { withAndroidManifest:(config, action) => action(config),
      AndroidConfig:{Manifest:{getMainApplicationOrThrow:() => app,
        addMetaDataItemToMainApplication:(application, name, value) => { application[name] = value; }}} },
  });
  plugin({modResults:{}});
  assert.deepEqual(app, {firebase_messaging_auto_init_enabled:'false',firebase_analytics_collection_enabled:'false'});
});

test('actual Vite renderer selects a module without analytics SDK imports', () => {
  const file = 'apps/desktop/vite.renderer.config.ts';
  const alias = './analytics/tapdbClient';
  for (const profile of [own, null]) {
    const config = runSource(file, {
      '../../scripts/shared/client-endpoint-build-env.cjs':{loadNativeEndpointProfile:() => profile},
      'vite':{ defineConfig: value => value }, '@vitejs/plugin-react': () => ({}),
    });
    const aliases = config.default({command:'build'}).resolve.alias;
    if (!profile) { assert.equal(aliases[alias], undefined); continue; }
    const filename = path.relative(root, aliases[alias]);
    assert.equal(typeof runSource(filename).initTapdb, 'function');
    assert.doesNotMatch(fs.readFileSync(aliases[alias], 'utf8'), /^\s*(?:import\s|require\s*\()/m);
  }
});

test('analytics skips initialization and identity binding before consent or SDK methods', async () => {
  const taps = runSource('apps/mobile/src/analytics/mobileTapdb.ts', {
    'expo-constants':{}, 'react-native':{ Platform:{OS:'android'} },
    'xdt-tapdb':{initializeTapdb:deny, clearTapdbUser:deny, setTapdbUserId:deny},
    './analyticsConsentStore':{hydrateAnalyticsConsent:deny,isAnalyticsAllowed:deny},
  });
  assert.deepEqual(await taps.initMobileTapdb(), {ok:false,reason:'missing_config'});
  await taps.setTapdbUser('alias', 'alias');
  await taps.stopMobileTapdbReporting();
});

test('diagnostic uploads stop before reading consent, snapshots or transmission despite a valid old target', async () => {
  const relative = 'apps/desktop/src/main/log-upload/logUploadTarget.ts';
  assert.equal(runSource(relative).resolveLogUploadTarget({region:'cn',raw:upstreamTarget}), null);
  assert.equal(runSource(relative, {}, {profile:null}).resolveLogUploadTarget({region:'cn',raw:upstreamTarget}).project, 'example');
  const diagnostic = runSource('apps/mobile/src/debug/diagnosticUpload.ts');
  const runtime = {env:{ EXPO_PUBLIC_CINDY_LOG_UPLOAD_TARGET:upstreamTarget }};
  const mobile = runSource('apps/mobile/src/debug/mobileDiagnosticUpload.ts', {
    './diagnosticUpload':diagnostic, '@/config/env':{AUTH_REGION:'cn'}, './localDiagnostics':{diagnosticSnapshot:deny},
    '@/update/updateConsentGate':{hydratePrivacyConsent:deny}, 'expo-crypto':{getRandomBytes:deny},
    'expo/fetch':{fetch:deny}, 'react-native':{Platform:{OS:'android',Version:35}},
  }, {runtime});
  assert.equal(mobile.diagnosticUploadConfigured(), false);
  assert.deepEqual(await mobile.uploadMobileDiagnostics(), {kind:'unavailable'});
});

test('push startup, stored opt-in, manual opt-in, token diagnostics and mesh registration all stop locally', async () => {
  const platform = {Platform:{OS:'ios'}};
  const mocks = { 'react-native':platform, '@react-native-async-storage/async-storage':{getItem:deny,setItem:deny},
    './nativeNotifications':{ getDevicePushTokenAsync:deny, getPermissionsAsync:deny },
    '@/auth/authOwnerGeneration':{getMobileAuthOwner:deny}, 'expo-modules-core':{requireOptionalNativeModule:deny} };
  const push = runSource('apps/mobile/src/notifications/pushNotifications.ts', mocks);
  assert.equal(push.isPushSupported(), false);
  assert.equal(runSource('apps/mobile/src/notifications/pushNotifications.ts', mocks, {profile:null}).isPushSupported(), true);
  assert.equal(await push.readPushEnabled(), false);
  assert.equal(await push.syncPushRegistration({enabled:true,apiFetch:deny}), 'unsupported');
  assert.equal(await push.enablePushNotifications({apiFetch:deny,onEnabled:deny}), 'unsupported');
  const diagnostics = runSource('apps/mobile/src/notifications/pushDiagnostics.ts', mocks);
  assert.equal(await diagnostics.readIosPushDiagnostic(deny), null);
  const mesh = runSource('apps/mobile/src/device-link/agentNetNotifications.ts', {
    '../../modules/cindy-agent-net/src':{agentNetNative:{beginNotificationScope:deny,configureNotifications:deny}},
  });
  let authChecks = 0;
  mesh.updateMobileAgentNetNotificationTrust({}, [], () => { authChecks++; }, 1);
  assert.equal(authChecks, 1);
});

test('desktop release and beta metadata use owner feed, no cookies or redirects and no request with empty feed', async () => {
  const targets = [];
  let feed = own.cn + '/cn/updates';
  const electron = { app:{isPackaged:true}, net:{request(target) {
    targets.push(target);
    const req = new EventEmitter();
    req.end = () => queueMicrotask(() => req.emit('error', new Error('offline')));
    req.abort = () => {};
    return req;
  }} };
  const mocks = {'electron':electron, './clientEndpointsService':{getClientEndpoint:() => feed},
    './logger':{createLogger:() => log}, './canaryFlagStore':{read:() => false},
    './updateChannelStore':{isBetaChannelEnabled:() => false}, '../shared/updateChannelCapability':{supportsBetaUpdateChannel:() => true},
    '@cindy/maker-shared/update-channel':{resolveUpdateChannel:() => 'release'}};
  const runtime = {platform:'win32',arch:'x64',env:{XDT_CDN_BASE_URL:'https://stale.invalid'}};
  const file = 'apps/desktop/src/main/manifestService.ts';
  const manifest = runSource(file, mocks, {runtime});
  assert.equal(manifest.getBaseUrl(), feed);
  assert.equal(await manifest.fetchManifest(200), null);
  assert.equal(await manifest.probeBetaManifest(200), false);
  assert.equal(targets.length, 2);
  for (const target of targets) {
    assert.equal(new URL(target.url).origin, own.cn);
    assert.equal(target.redirect, 'error');
    assert.equal(target.useSessionCookies, false);
  }
  feed = '';
  assert.equal(await manifest.fetchManifest(200), null);
  assert.equal(await manifest.probeBetaManifest(200), false);
  assert.equal(targets.length, 2);
  assert.equal(runSource(file, mocks, {profile:null,runtime}).getBaseUrl(), 'https://stale.invalid');
});

test('packaged Linux asks for a local harness before any vendor download when empty', async () => {
  const lookup = [];
  const runtime = {platform:'linux',arch:'x64',env:{},pid:1};
  const api = runSource('apps/desktop/src/main/agent-binaries/linux-runtime-fallback.ts', {
    'electron':{app:{isPackaged:true,getPath:() => temp}},
    'node:child_process':{execFile:(file,args,opts,cb) => { lookup.push(file); cb(new Error('not installed')); }},
    '../../../../../tools/claude/latest.json':{version:'1.0.0'},
    '../../../../../tools/codex/latest.json':{version:'1.0.0'}, '../downloader/index.js':{download:deny},
  }, {runtime});
  for (const kind of ['codex','claude-code']) {
    const status = await api.prepareLinuxRuntimeFallback(kind);
    assert.equal(status.ready, false);
    assert.equal(status.installed, false);
    assert.match(status.error, /Install .* locally/);
  }
  assert.deepEqual(lookup, ['/bin/sh','/bin/sh']);
});

test('desktop computer-control installation is rejected before a subprocess, download or proxy query', async () => {
  const file = 'apps/desktop/src/main/mcp-integrations/computer.ts';
  const { createComputerRuntime } = runSource(file, {
    '../logger.js':{createLogger:() => log}, 'node:child_process':{spawn:deny},
  });
  const agent = createComputerRuntime({managedDriverDownloads:false,downloadEdition:'cn',
    getPath:deny,powerMonitor:{},outboundFetch:deny,resolveOutboundProxy:deny});
  await assert.rejects(agent.installComputerDriver(deny), {code:'SELFHOST_DRIVER_NOT_CONFIGURED'});
});

test('desktop remote desktop config and mobile viewer never select public STUN in selfhost mode', async () => {
  const thirdParty = [{urls:'stun:server.example:3478'}];
  for (const profile of [own, null]) {
    const view = runSource('apps/mobile/src/remote-desktop/viewerHtml.ts', {
      '@cindy/maker-shared/remote-desktop-mobile':{remoteDesktopViewerHtml:(a,b,options) => options},
      '@cindy/device-link':{REMOTE_DESKTOP_ICE_SERVERS:thirdParty},
    }, {profile});
    assert.deepEqual(view.remoteDesktopViewerHtml('s','f').iceServers, profile ? [] : thirdParty);
  }
  const ice = runSource('apps/desktop/src/main/remote-desktop/iceConfig.ts', {
    '@cindy/device-link':{resolveDesktopIceServers:deny}, '../device-link/deviceLinkApi.desktop.js':{deviceLinkApiFetch:deny},
  });
  assert.deepEqual(await ice.loadDesktopIceServers(), []);
});

test('owned heartbeat disallows redirects; terms use the regional owner and upstream uses its prior links', async () => {
  let heartbeat;
  const requests = [];
  const state = {mode:'cloud',isAuthenticated:true,user:{id:'synthetic'}};
  const app = runSource('apps/desktop/src/main/heartbeatService.ts', {
    './authManager':{getAuthState:() => state,getActiveAuthRealm:() => 'cn',onAuthStateChange:() => () => {}},
    './logger':{createLogger:() => log}, './clientEndpointsService':{getClientEndpoint:() => own.cn + '/cn/presence'},
    './lifecycle':{onQuit() {}}, '@cindy/heartbeat-client':{createHeartbeatClient: options => { heartbeat = options; return {stop(){}}; }},
    './maker-host/outbound-fetch.desktop':{outboundFetch:async (url, options) => { requests.push([url, options]); }},
  });
  app.initHeartbeatService();
  await heartbeat.fetchImpl(heartbeat.endpoint, {method:'POST',redirect:'follow'});
  assert.deepEqual(requests, [[own.cn + '/cn/presence',{method:'POST',redirect:'error'}]]);
  for (const region of ['cn','global']) {
    for (const [file, mocks] of [
      ['apps/mobile/src/config/legalLinks.ts',{'@/config/env':{AUTH_REGION:region}}],
      ['apps/desktop/src/shared/legalLinks.ts',{'./brandRegion':{CURRENT_CINDY_REGION:region}}],
    ]) {
      assert.equal(runSource(file, mocks).LEGAL_LINKS.privacyPolicy, own[region] + '/' + region + '/privacy');
      assert.equal(runSource(file, mocks, {profile:null}).LEGAL_LINKS.termsOfService,
        region === 'global' ? 'https://cindy.app/terms' : 'https://cindy.cn/terms');
    }
  }
});
