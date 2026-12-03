import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createLocalProvider } from '../../../../selfhost/deploy/local-provider.mjs';
import { buildUserProvider } from '@cindy/model-providers';
import { customProviderSecretStorageKey } from '../../../desktop/src/shared/providerSecrets.ts';
import { dataOwnerStorageKey } from '../../../desktop/src/main/dataOwnerPath.ts';
import { hasCustomProviderCredential } from '../../../desktop/src/main/maker-host/provider-connection-state.ts';
import { createProviderRouteResolver } from './provider-credentials.mjs';

const agent = 'claude-code';
const model = 'tencent-cloud/deepseek-v4.1-flash-1017';
const baseUrl = 'http://127.0.0.1:3425';
const config = { id: 'local-deepseek', name: 'DeepSeek', runtimes: { [agent]: { baseUrl, models: [{ id: model }] } } };
const secret = 'synthetic-only-test-value';
const keys = { [agent]: secret };
const pair = () => true;
const storageKey = id => 'owner_' + dataOwnerStorageKey('local') + '_' + customProviderSecretStorageKey(id, agent);
function fixture(t, extra = {}) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'local-provider-'));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const options = { dir, binary: '/synthetic/claude', storageKey,
    probe: async (stage, id) => {
      assert.equal(stage.sessionKeys.get(id), secret);
      assert.equal(stage.providerEnv.ANTHROPIC_AUTH_TOKEN, undefined);
      assert(!fs.readFileSync(path.join(stage.providerDir, 'profiles', id + '.json'), 'utf8').includes(secret));
      return { ok: true, model, result: { text: 'synthetic' } };
    }, ...extra };
  return { dir, options, local: createLocalProvider(options) };
}

test('local settings share the active tested route with Host views and Claude, without persisting its key', async t => {
  const { dir, options, local } = fixture(t);
  assert.deepEqual(local.configs(), []);
  const resolve = createProviderRouteResolver({ ownerId: 'local', store: local,
    catalog: async () => ({ providers: local.configs().map(c => buildUserProvider(c)) }) });
  await assert.rejects(local.invoke('create', [config, keys], () => false));
  await assert.rejects(local.invoke('create', [config, {}], pair));
  const testOnly = await local.invoke('test', [{ kind: 'adhoc', spec: { agent, baseUrl, modelId: model, authMethod: 'apiKey', apiKey: secret } }], pair);
  assert(testOnly.ok); assert.deepEqual(local.configs(), []);
  const res = await local.invoke('create', [config, keys], pair);
  assert(res.ok); assert(!JSON.stringify(res).includes(secret));
  const provider = buildUserProvider(local.configs()[0]);
  assert(hasCustomProviderCredential(provider, id => local.read(storageKey(id))));
  assert.equal((await resolve(config.id, agent)).apiKey, secret);
  assert.equal((await resolve(config.id, agent)).rawUrl, baseUrl);
  assert.equal(local.read('other_'+storageKey(config.id)), null);
  for (const f of ['providers.json', 'profiles/' + config.id + '.json']) {
    assert(!fs.readFileSync(path.join(dir, f), 'utf8').includes(secret));
  }
  const reopened = createLocalProvider(options);
  assert.equal(reopened.configs()[0].id, config.id);
  assert.equal(reopened.read(storageKey(config.id)), secret);
  await local.invoke('delete', [config.id], pair);
  await assert.rejects(resolve(config.id, agent));
  assert.deepEqual(reopened.configs(), []);
});

test('unapproved routes, failed tests and a revoked in-flight request cannot activate a provider', async t => {
  let calls = 0, authorized = true;
  const { local } = fixture(t, { probe: async () => { calls++; authorized = false; return { ok: true, model, result: { text: 'synthetic' } }; } });
  const wrong = { ...config, runtimes: { [agent]: { ...config.runtimes[agent], baseUrl: 'http://127.0.0.1:1' } } };
  await assert.rejects(local.invoke('create', [wrong, keys], pair));
  assert.equal(calls, 0);
  await assert.rejects(local.invoke('create', [config, keys], () => authorized));
  assert.equal(calls, 1); assert.deepEqual(local.configs(), []);
  const failed = fixture(t, { probe: async () => { throw new Error(secret); } }).local;
  await assert.rejects(failed.invoke('create', [config, keys], pair), { message: 'LOCAL_PROVIDER_TEST_FAILED' });
  assert.deepEqual(failed.configs(), []);
});

test('saved connection uses only the explicit reference, switching and revocation drop the prior route', async t => {
  const { local } = fixture(t);
  await local.invoke('create', [config, keys], pair);
  assert.equal(local.read(storageKey(config.id)), secret);
  const other = { ...config, id: 'second' };
  await local.invoke('create', [other, keys], pair);
  assert.equal(local.read(storageKey(config.id)), null);
  assert.equal(local.read(storageKey(other.id)), secret);
  await local.invoke('test', [{ kind: 'saved', providerId: config.id, agent }], pair);
  assert.equal(local.read(storageKey(other.id)), null);
  assert.equal(local.read(storageKey(config.id)), secret);
  local.close(); assert.equal(local.read(storageKey(config.id)), null);
  await assert.rejects(local.invoke('create', [other, keys], pair));
});

test('revocation invalidates an in-flight update and cannot recreate provider or secret', async t => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'local-provider-race-'));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  let release, calls = 0;
  const blocked = new Promise(resolve => { release = resolve; });
  const options = { dir, binary: '/synthetic/claude', storageKey,
    probe: async (_stage, id) => {
      calls += 1;
      if (calls === 2) await blocked;
      return { ok: true, model, result: { text: 'synthetic' } };
    } };
  const local = createLocalProvider(options);
  await local.invoke('create', [config, keys], pair);
  const pending = local.invoke('update', [config, keys], pair);
  await new Promise(resolve => setTimeout(resolve, 20));
  assert.deepEqual(await local.invoke('delete', [config.id], pair), { ok: true });
  release();
  await assert.rejects(pending, /LOCAL_OWNER_CHANGED/);
  assert.deepEqual(local.configs(), []);
  assert.equal(local.read(storageKey(config.id)), null);
});

test('a failed saved-provider retest removes the persisted secret', async t => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'local-provider-fail-'));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const options = { dir, binary: '/synthetic/claude', storageKey,
    probe: async () => ({ ok: true, model, result: { text: 'synthetic' } }) };
  const local = createLocalProvider(options);
  await local.invoke('create', [config, keys], pair);
  assert.equal(local.read(storageKey(config.id)), secret);
  const failing = createLocalProvider({ ...options, probe: async () => { throw new Error('probe failed'); } });
  await assert.rejects(failing.invoke('test', [{ kind: 'saved', providerId: config.id, agent }], pair), /LOCAL_PROVIDER_TEST_FAILED/);
  assert.equal(failing.read(storageKey(config.id)), null);
});
