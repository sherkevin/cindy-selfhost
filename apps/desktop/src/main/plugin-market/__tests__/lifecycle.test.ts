/*
 * 测试价值（D14-02 · MCP、插件市场、发布和更新 · T06）
 * - 生产入口与可观察结果：真实 discoverMarketplace 发现自定义市场中的两个版本，真实
 *   installCustomMarketPlugin 完成安装/升级，真实 obtainGhostInstallConsent 求出安装与升级授权，
 *  真实 createGhostSecretStore 保存/轮换/卸载凭据，真实 PluginMarketLedger 记录版本，
 *  真实 createGhostUninstallDataCleanup 清理凭据、KV、私有文件、下载与引擎账号。
 * - Bug／规则依据：PRD 判据「发现、安装、授权、升级和卸载，校验版本及凭据生命周期」；
 *   docs/dev-rules/plugin-security-and-authoring.md §5：同来源升级不得要求重装或重新授权，
 *   凭据必须绑定物理安装并在卸载时清除。
 * - 现有覆盖缺口：sources-discover、service、install、ghostInstallConsent、ghostSecretStoreCore、
 *   ghostUninstallDataCore 各有单点测试，但没有一条串起「发现 → 安装 → 授权 → 升级 → 卸载」
 *   并同时断言版本、授权与凭据生命周期的生产入口用例。
 * - 最小失败输入：升级时 expectedVersion 仍为 1.0.0；或升级后凭据键丢失；或卸载只删包不删
 *   凭据/KV。任一都会让本文件失败。
 * - tier：unit（真实临时目录与真实业务模块；只在 Electron 运行时、包打包/装入端口使用受控夹具，
 *   不访问网络或外部服务）。
 * - 实测耗时：见本文件提交时的运行回执（Node 24 / vitest 3）。
 */
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import assert from 'node:assert/strict';

import { describe, it, vi } from 'vitest';

const brain = vi.hoisted(() => ({
  state: {
    installDir: '',
    installed: null as null | {
      manifest: GhostManifest;
      dir: string;
      enabled: boolean;
      approval: { state: 'approved'; revision: string };
    },
    installs: [] as Array<{
      version: string;
      tempPath: string;
      options: Record<string, unknown>;
    }>,
    revision: 0,
  },
  getGhostManager: () => ({
    async inspect(tempPath: string) {
      const fs = await import('node:fs');
      const raw = JSON.parse(fs.readFileSync(tempPath, 'utf8')) as {
        manifest: GhostManifest;
        sha256: string;
      };
      return {
        manifest: raw.manifest,
        canonicalManifest: raw.manifest,
        unsupportedLegacySlots: [],
        trust: {
          level: 'unverified',
          publisherSigned: false,
          publisherVerified: false,
          reviewed: false,
        },
        packageSha256: raw.sha256,
      };
    },
  }),
  async installOrUpdateMarketGhostPackage(
    tempPath: string,
    options: {
      afterCommitInLock?: (
        installed: {
          manifest: GhostManifest;
          dir: string;
          enabled: boolean;
          approval: { state: 'approved'; revision: string };
        },
        evidence: {
          rawManifestSha256: string;
          legacyManifestDigest: string;
          canonicalManifest: GhostManifest;
        },
      ) => void | Promise<void>;
      expectedInstalledApproval?: string;
    },
  ) {
    const fs = await import('node:fs');
    const path = await import('node:path');
    const raw = JSON.parse(fs.readFileSync(tempPath, 'utf8')) as {
      manifest: GhostManifest;
      sha256: string;
    };
    const dir = brain.state.installDir;
    fs.mkdirSync(dir, { recursive: true });
    fs.writeFileSync(path.join(dir, 'ghost.json'), JSON.stringify(raw.manifest));
    brain.state.revision += 1;
    const installed = {
      manifest: raw.manifest,
      dir,
      enabled: true,
      approval: { state: 'approved' as const, revision: `revision-${brain.state.revision}` },
    };
    brain.state.installed = installed;
    brain.state.installs.push({ version: String(raw.manifest.version), tempPath, options });
    await options.afterCommitInLock?.(installed, {
      rawManifestSha256: raw.sha256,
      legacyManifestDigest: raw.sha256,
      canonicalManifest: raw.manifest,
    });
    return installed;
  },
  rejectReservedGhostIdForCustomMarket() {},
}));

const forge = vi.hoisted(() => ({
  state: { nextManifest: null as GhostManifest | null },
  async packGhostDirToFile(_pluginDir: string, tempPath: string) {
    const fs = await import('node:fs');
    const crypto = await import('node:crypto');
    if (!forge.state.nextManifest) throw new Error('test fixture did not set nextManifest');
    const manifest = forge.state.nextManifest;
    const sha256 = crypto.createHash('sha256').update(JSON.stringify(manifest)).digest('hex');
    fs.writeFileSync(tempPath, JSON.stringify({ manifest, sha256 }));
    return { ok: true as const, manifest, buf: Buffer.from(JSON.stringify({ manifest, sha256 })) };
  },
}));

vi.mock('electron', () => ({
  app: { getPath: vi.fn(() => os.tmpdir()) },
}));
vi.mock('../../logger.js', () => ({
  createLogger: () => ({ debug() {}, info() {}, warn() {}, error() {} }),
}));
vi.mock('../../cindy-brain/index.js', () => brain);
vi.mock('../../cindy-brain/forge.js', () => forge);

import { discoverMarketplace } from '../sources/discover';
import { installCustomMarketPlugin } from '../install';
import { PluginMarketLedger, ghostManifestDigest } from '../ledger';
import { obtainGhostInstallConsent } from '../../cindy-brain/ghostInstallConsent';
import { createGhostSecretStore } from '../../secrets/ghostSecretStoreCore';
import { createGhostUninstallDataCleanup } from '../../cindy-brain/ghostUninstallDataCore';
import { createGhostKvStore } from '../../cindy-brain/ghostKvStore';
import { ghostInstallApprovalToken } from '../../../shared/ghost';
import type { GhostInstallConsentRequest } from '../../../shared/ghostInstallConsent';
import type { GhostManifest } from '../../../shared/ghost';
import {
  customMarketPluginId,
  customMarketReleaseId,
  marketSourceKey,
} from '../../../shared/pluginMarket';
import * as brainModule from '../../cindy-brain/index.js';
import * as forgeModule from '../../cindy-brain/forge.js';

const BRAIN = brainModule as unknown as typeof brain;
const FORGE = forgeModule as unknown as typeof forge;

function baseManifest(version = '1.0.0') {
  return {
    schemaVersion: 3 as const,
    minCindyVersion: '0.1.61',
    id: 'demo',
    name: 'Lifecycle Demo',
    description: 'Lifecycle fixture',
    author: 'Cindy',
    version,
    kind: 'chip' as const,
    entry: 'main.js',
    settingsHtml: 'settings.html',
    network: {
      hosts: ['api.example.com'],
      secrets: [
        {
          key: 'api_key',
          label: 'API key',
          inject: { header: 'Authorization', format: 'Bearer {value}' },
        },
      ],
    },
    setup: { requires: [{ anyOf: ['secret:api_key'] }] },
    tools: [{ name: 'ping', description: 'ping' }],
  };
}

function writePlugin(pluginDir: string, manifest: Record<string, unknown>) {
  fs.writeFileSync(path.join(pluginDir, 'ghost.json'), JSON.stringify(manifest));
  fs.writeFileSync(path.join(pluginDir, 'main.js'), '// entry');
  fs.writeFileSync(path.join(pluginDir, 'settings.html'), '<html></html>');
}

describe('D14-02 Plugin lifecycle: discover, install, authorize, upgrade, uninstall', () => {
  it('blocks a permission-expanding upgrade when the user declines and records no new grant', async () => {
    const installed = {
      manifest: baseManifest('1.0.0') as GhostManifest,
      dir: '/tmp/d14-installed',
      enabled: true,
      approval: { state: 'approved' as const, revision: 'revision-1' },
    };
    const next = { ...baseManifest('2.0.0'), fs: true as const } as GhostManifest;
    const shown: string[] = [];
    let prompted = 0;
    await assert.rejects(
      () =>
        obtainGhostInstallConsent(
          {
            mode: 'prompt',
            initiator: 'user',
            origin: 'custom-market',
            originLabel: 'test-market',
            prompt: async (request) => {
              prompted += 1;
              assert.equal(request.facts.kind, 'update');
              if (request.facts.kind !== 'update') throw new Error('expected update facts');
              shown.push(...request.facts.added.map((item) => item.key));
              return false;
            },
          },
          installed,
          next,
          'a'.repeat(64),
        ),
      (error: unknown) =>
        typeof error === 'object' &&
        error !== null &&
        (error as { code?: unknown }).code === 'MUTATION_CANCELLED',
    );
    assert.equal(prompted, 1);
    assert.deepEqual(shown, ['fs']);
  });

  it('keeps version and credential lifecycle intact across the whole chain', async () => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), 'cindy-d14-02-'));
    try {
      const marketRoot = path.join(root, 'market');
      const pluginDir = path.join(marketRoot, 'plugins', 'demo');
      fs.mkdirSync(pluginDir, { recursive: true });
      writePlugin(pluginDir, baseManifest('1.0.0'));
      fs.mkdirSync(path.join(marketRoot, '.agents', 'plugins'), { recursive: true });
      fs.writeFileSync(
        path.join(marketRoot, '.agents', 'plugins', 'marketplace.json'),
        JSON.stringify({ name: 'test-market', plugins: [{ name: 'demo', source: 'plugins/demo' }] }),
      );

      BRAIN.state.installDir = path.join(root, 'installed');
      BRAIN.state.installed = null;
      BRAIN.state.installs = [];
      BRAIN.state.revision = 0;

      const discoveredV1 = await discoverMarketplace(marketRoot);
      assert.equal(discoveredV1.ok, true);
      if (!discoveredV1.ok) throw new Error(discoveredV1.code);
      assert.equal(discoveredV1.marketplace.plugins.length, 1);
      const pluginV1 = discoveredV1.marketplace.plugins[0]!;
      assert.equal(pluginV1.version, '1.0.0');

      const ledger = new PluginMarketLedger(path.join(root, 'ledger.json'));
      const pluginId = customMarketPluginId('test-market', 'demo');
      const sourceKey = marketSourceKey({ type: 'local', path: marketRoot });
      const prompts: Array<Omit<GhostInstallConsentRequest, 'requestId'>> = [];

      const recordFor = (
        manifest: GhostManifest,
        evidence: { rawManifestSha256: string },
      ) => ({
        pluginId,
        ghostId: manifest.id,
        releaseId: customMarketReleaseId('test-market', manifest.id, manifest.version),
        version: manifest.version,
        sha256: evidence.rawManifestSha256,
        scope: 'public' as const,
        organizationId: null,
        namespace: null,
        source: 'local-market' as const,
        sourceKey,
        installed: true,
        updatedAt: new Date().toISOString(),
        manifestDigest: ghostManifestDigest(manifest),
        rawManifestSha256: evidence.rawManifestSha256,
      });

      const install = async (
        plugin: typeof pluginV1,
        options: { expectedVersion?: string; expectedInstalledApproval?: string } = {},
      ) => {
        FORGE.state.nextManifest = plugin.manifest;
        return installCustomMarketPlugin({
          pluginDir: plugin.dir,
          expected: plugin.manifest,
          expectedGhostId: plugin.ghostId,
          expectedVersion: options.expectedVersion ?? plugin.version,
          ...(options.expectedInstalledApproval
            ? { expectedInstalledApproval: options.expectedInstalledApproval }
            : {}),
          resolveConsent: async (manifest, packageSha256) =>
            obtainGhostInstallConsent(
              {
                mode: 'prompt',
                initiator: 'user',
                origin: 'custom-market',
                originLabel: 'test-market',
                prompt: async (request) => {
                  prompts.push(request);
                  return true;
                },
              },
              BRAIN.state.installed,
              manifest,
              packageSha256,
            ),
          afterCommit: async (installed, _packedManifest, evidence) => {
            ledger.upsertInstallation(recordFor(installed.manifest, evidence));
          },
        });
      };

      const installedV1 = await install(pluginV1);
      assert.equal(installedV1.ghost.manifest.version, '1.0.0');
      assert.equal(BRAIN.state.installs.length, 1);
      assert.equal(prompts.length, 1);
      assert.equal(prompts[0]!.facts.kind, 'install');
      if (prompts[0]!.facts.kind !== 'install') throw new Error('expected install consent facts');
      assert.deepEqual(
        prompts[0]!.facts.permissions.map((permission) => permission.key),
        ['network:host:api.example.com', 'network:secret:api_key', 'code'],
      );
      assert.equal(
        ledger.installationForPlugin({ ghostId: 'demo', namespace: null })?.version,
        '1.0.0',
      );

      // Credential issuance after the first install. The key is instance-scoped, so it
      // must survive a same-source upgrade rather than requiring re-installation.
      const secretMap = new Map<string, string>();
      const secretIo = {
        read: (key: string) => secretMap.get(key) ?? null,
        readStrict: (key: string) => secretMap.get(key) ?? null,
        saved: (key: string) => secretMap.has(key),
        write: (key: string, value: string) => {
          secretMap.set(key, value);
          return true;
        },
        remove: (key: string) => {
          secretMap.delete(key);
          return { success: true } as const;
        },
        list: () => [...secretMap.keys()],
      };
      const secrets = createGhostSecretStore(secretIo, { warn() {} });
      assert.equal(secrets.storeGhostSecret('demo', 'api_key', 'token-value-v1'), true);
      assert.equal(secrets.readGhostSecret('demo', 'api_key'), 'token-value-v1');
      assert.equal(secrets.readGhostSecretTail('demo', 'api_key'), 'e-v1');

      // Version gate: a package that advanced to 2.0.0 cannot be installed under the
      // previously reviewed 1.0.0 identity. This must fail before any runtime install.
      writePlugin(pluginDir, baseManifest('2.0.0'));
      const discoveredV2 = await discoverMarketplace(marketRoot);
      assert.equal(discoveredV2.ok, true);
      if (!discoveredV2.ok) throw new Error(discoveredV2.code);
      const pluginV2 = discoveredV2.marketplace.plugins[0]!;
      assert.equal(pluginV2.version, '2.0.0');
      await assert.rejects(
        () => install(pluginV2, { expectedVersion: '1.0.0' }),
        (error: unknown) =>
          typeof error === 'object' &&
          error !== null &&
          (error as { code?: unknown }).code === 'PRECONDITION_FAILED',
      );
      assert.equal(BRAIN.state.installs.length, 1);

      // Same permissions on upgrade: the real consent module must not re-prompt, and
      // the existing credential must remain readable after the package version changes.
      const installedV2 = await install(pluginV2, {
        expectedInstalledApproval: ghostInstallApprovalToken(BRAIN.state.installed!.approval),
      });
      assert.equal(installedV2.ghost.manifest.version, '2.0.0');
      assert.equal(BRAIN.state.installs.length, 2);
      assert.equal(prompts.length, 1);
      const secondConsent = BRAIN.state.installs[1]!.options.consent as
        | { mode?: string }
        | undefined;
      assert.equal(secondConsent?.mode, 'unprompted');
      const ledgerV2 = ledger.installationForPlugin({ ghostId: 'demo', namespace: null });
      assert.equal(ledgerV2?.version, '2.0.0');
      assert.equal(ledgerV2?.releaseId, customMarketReleaseId('test-market', 'demo', '2.0.0'));
      assert.equal(secrets.readGhostSecret('demo', 'api_key'), 'token-value-v1');

      // Credential rotation after upgrade: the same instance key observes the new value
      // and the old tail fingerprint is replaced.
      assert.equal(secrets.storeGhostSecret('demo', 'api_key', 'token-value-v2'), true);
      assert.equal(secrets.readGhostSecret('demo', 'api_key'), 'token-value-v2');
      assert.equal(secrets.readGhostSecretTail('demo', 'api_key'), 'e-v2');

      // Real uninstall cleanup. The package removal port is outside this focused test,
      // but all user data owned by the physical installation must be removed atomically
      // and the ledger must retain a tombstone with the last verified version.
      const kv = createGhostKvStore({ getRootDir: () => path.join(root, 'kv') });
      kv.write('demo', { theme: 'dark' });
      const privateDir = path.join(root, 'private');
      fs.mkdirSync(privateDir, { recursive: true });
      fs.writeFileSync(path.join(privateDir, 'note.txt'), 'private');
      const downloads = path.join(root, 'downloads');
      fs.mkdirSync(downloads, { recursive: true });
      fs.writeFileSync(path.join(downloads, 'file.bin'), 'download');
      const handoff = path.join(root, 'handoff');
      fs.mkdirSync(handoff, { recursive: true });
      fs.writeFileSync(path.join(handoff, 'handoff.json'), '{}');
      const engineAccounts = path.join(root, 'engine-accounts');
      fs.mkdirSync(engineAccounts, { recursive: true });
      fs.writeFileSync(path.join(engineAccounts, 'account.json'), '{}');
      const publishedModels = createGhostKvStore({ getRootDir: () => path.join(root, 'models') });
      const publishedHarnesses = createGhostKvStore({
        getRootDir: () => path.join(root, 'harnesses'),
      });
      publishedModels.write('demo', { model: 'x' });
      publishedHarnesses.write('demo', { harness: 'y' });

      const cleanup = createGhostUninstallDataCleanup({
        withCredentialMutation: async (_id, remove) => remove(),
        removeSecrets: (id) => secrets.removeGhostSecrets(id, { requireRemoved: true }),
        stores: () => ({
          kv,
          'published-models': publishedModels,
          'published-harnesses': publishedHarnesses,
        }),
        removeDownloads: async () => fs.rmSync(downloads, { recursive: true, force: true }),
        privateFiles: () => privateDir,
        removeHandoff: async () => fs.rmSync(handoff, { recursive: true, force: true }),
        removeEngineAccounts: async () => fs.rmSync(engineAccounts, { recursive: true, force: true }),
        warn: (message, details) => {
          throw new Error(`unexpected uninstall cleanup warning: ${message} ${JSON.stringify(details)}`);
        },
      });
      assert.equal(await cleanup('demo', () => {}), true);
      assert.equal(secrets.readGhostSecret('demo', 'api_key'), null);
      assert.equal(secrets.readGhostSecretTail('demo', 'api_key'), null);
      assert.deepEqual(kv.read('demo'), {});
      assert.equal(fs.existsSync(privateDir), false);
      assert.equal(fs.existsSync(downloads), false);
      assert.equal(fs.existsSync(handoff), false);
      assert.equal(fs.existsSync(engineAccounts), false);
      assert.deepEqual(publishedModels.read('demo'), {});
      assert.deepEqual(publishedHarnesses.read('demo'), {});

      ledger.markRemovedRecord(ledgerV2!, 'user-1');
      const removed = ledger.installationForPlugin({ ghostId: 'demo', namespace: null });
      assert.equal(removed?.installed, false);
      assert.equal(removed?.version, '2.0.0');
      assert.equal(ledger.isDefaultInstallSuppressed('user-1', pluginId), true);
    } finally {
      fs.rmSync(root, { recursive: true, force: true });
    }
  });
});
