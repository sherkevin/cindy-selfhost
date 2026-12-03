import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { listProviders, saveProvider, testProvider, removeProvider } from './provider-settings-page.mjs';

const agent = 'claude-code';
const endpoint = 'http://127.0.0.1:3425';
const models = new Set(['tencent-cloud/deepseek-v4.1-flash-1017', 'tencent-cloud/deepseek-v4.1-flash-1017[1m]']);
const idOk = id => typeof id === 'string' && /^[a-z0-9][a-z0-9-]{0,39}$/.test(id)
  && !['xd', 'cindy', 'openai', 'anthropic', 'xai', 'codex', 'pi'].includes(id);
const approved = p => p && idOk(p.id) && p.baseUrl === endpoint && models.has(p.model);
const error = code => { throw new Error(code); };

// Local provider secrets are user-entered, never inherited from the developer
// environment. They are encrypted at rest under the owner's private profile so
// a normal restart can recover the same route; neither plaintext nor env values
// are read or logged.
function secretPath(dir, id) { return path.join(dir, 'profiles', id + '.secret'); }
function masterPath(dir) { return path.join(dir, 'profiles', '.key'); }
function master(dir) {
  const file = masterPath(dir);
  try { return fs.readFileSync(file); }
  catch (e) {
    if (e?.code !== 'ENOENT') throw e;
    fs.mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 });
    const key = crypto.randomBytes(32);
    fs.writeFileSync(file, key, { mode: 0o600, flag: 'wx' });
    return key;
  }
}
function writeSecret(dir, id, value) {
  const iv = crypto.randomBytes(12);
  const cipher = crypto.createCipheriv('aes-256-gcm', master(dir), iv);
  const data = Buffer.concat([cipher.update(value, 'utf8'), cipher.final()]);
  fs.writeFileSync(secretPath(dir, id), JSON.stringify({ iv: iv.toString('base64'), data: data.toString('base64'), tag: cipher.getAuthTag().toString('base64') }), { mode: 0o600 });
}
function readSecret(dir, id) {
  try {
    const record = JSON.parse(fs.readFileSync(secretPath(dir, id), 'utf8'));
    const decipher = crypto.createDecipheriv('aes-256-gcm', master(dir), Buffer.from(record.iv, 'base64'));
    decipher.setAuthTag(Buffer.from(record.tag, 'base64'));
    return Buffer.concat([decipher.update(Buffer.from(record.data, 'base64')), decipher.final()]).toString('utf8');
  } catch { return null; }
}

export function createLocalProvider({ dir, binary, python, storageKey, probe = testProvider }) {
  const options = { providerDir: dir, providerStateDir: path.join(dir, 'tests'), sessionKeys: new Map() };
  let closed = false;
  let generation = 0;
  const rows = () => listProviders(options).providers.filter(approved);
  function configs() {
    return closed ? [] : rows().map(({ id, name, baseUrl, model }) => ({
      id, name, runtimes: { [agent]: { baseUrl, wireProtocol: 'anthropic-messages', models: [{ id: model, name: model }] } },
    }));
  }
  function read(key) {
    if (closed) return null;
    const index = listProviders(options);
    const row = rows().find(item => key === storageKey(item.id));
    return row && index.activeId === row.id ? readSecret(dir, row.id) : null;
  }
  async function invoke(action, args, authorized) {
    if (closed || !authorized()) error('LOCAL_OWNER_REQUIRED');
    const [input, keys] = args;
    const testing = action === 'test';
    if (testing && input?.kind === 'cancel') return { ok: false, decision: 'cancelled' };
    const saved = testing && input?.kind === 'saved';
    const spec = testing && input?.kind === 'adhoc' ? input.spec : null;
    const id = action === 'delete' ? input : saved ? input.providerId : spec ? 'probe' : input?.id;
    if (!idOk(id)) error('INVALID_LOCAL_PROVIDER');
    const old = rows().find(item => item.id === id);
    if (action === 'delete') {
      if (!old) error('PROVIDER_NOT_FOUND');
      generation++;
      removeProvider(options, id); fs.rmSync(secretPath(dir, id), { force: true }); return { ok: true };
    }
    if (!['test', 'create', 'update'].includes(action) || (testing && !spec && !saved)
        || (action === 'create' && old) || ((action === 'update' || saved) && !old)) error('INVALID_LOCAL_PROVIDER');
    const rt = input?.runtimes?.[agent];
    if (testing ? (spec?.agent ?? input.agent) !== agent || (spec && spec.authMethod !== 'apiKey')
        : !rt || Object.keys(input.runtimes).length !== 1 || rt.models?.length !== 1
          || (input.auth && input.auth.method !== 'apiKey')) error('LOCAL_CLAUDE_ONLY');
    const route = spec ?? rt;
    if (route && ((route.wireProtocol && route.wireProtocol !== 'anthropic-messages') ||
        route.requestPath || Object.keys(route.headers ?? {}).length)) error('INVALID_LOCAL_ROUTE');
    const key = (spec ? spec.apiKey : keys?.[agent]) || (saved ? readSecret(dir, id) : null);
    if (!binary || typeof key !== 'string' || !key.trim()) error('LOCAL_PROVIDER_KEY_REQUIRED');
    const profile = saved ? old : {
      id, name: spec ? 'DeepSeek' : input.name, model: spec ? spec.modelId : rt.models[0].id,
      baseUrl: (route.baseUrl ?? '').replace(/\/+$/, ''), credentialEnv: 'ANTHROPIC_API_KEY',
    };
    if (!approved(profile)) error('LOCAL_PROVIDER_NOT_APPROVED');
    const ticket = ++generation;
    fs.mkdirSync(options.providerStateDir, { recursive: true, mode: 0o700 });
    const tmp = fs.mkdtempSync(path.join(options.providerStateDir, 'verify-'));
    const stage = { providerDir: tmp, providerStateDir: tmp, providerPython: python,
      providerCli: fileURLToPath(new URL('../models/model_cli.py', import.meta.url)),
      sessionKeys: new Map([[id, key]]), providerEnv: { PATH: process.env.PATH, HOME: tmp, TMPDIR: tmp, CINDY_CLAUDE_BINARY: binary } };
    const started = Date.now();
    try {
      saveProvider(stage, profile);
      const result = await probe(stage, id, 'Reply only with OK.');
      if (!result.ok || result.model !== profile.model || !result.result?.text?.trim()) error('LOCAL_TEST_FAILED');
      if (closed || ticket !== generation || !authorized()) error('LOCAL_OWNER_CHANGED');
      if (!spec) { saveProvider(options, { ...profile, activate: true }); writeSecret(dir, id, key); }
      return { ok: true, latencyMs: Date.now() - started };
    } catch (cause) {
      if (saved && ticket === generation) fs.rmSync(secretPath(dir, id), { force: true });
      if (cause?.message === 'LOCAL_OWNER_CHANGED') throw cause;
      error('LOCAL_PROVIDER_TEST_FAILED');
    } finally {
      stage.sessionKeys.clear(); fs.rmSync(tmp, { recursive: true, force: true });
    }
  }
  return { read, configs, invoke, close() { closed = true; generation++; } };
}
