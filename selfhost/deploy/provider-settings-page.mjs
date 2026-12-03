/**
 * Dedicated first-version BYOK provider page for the existing preview Web shell.
 * Profiles live under a private directory with environment references only; an
 * optional session key is held in memory for the test call and never written.
 */
import { readFileSync } from 'node:fs';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';

const HERE = path.dirname(fileURLToPath(import.meta.url));
export const PROVIDER_PAGE = path.join(HERE, 'provider-settings.html');
const execFileAsync = promisify(execFile);
const defaultSessionKeys = new Map();
const ENV_RE = /^[A-Z][A-Z0-9_]{0,63}$/;
const ID_RE = /^[a-z0-9][a-z0-9-]{0,63}$/;
const MODEL_RE = /^[^\s\x00-\x1f\x7f]{1,256}$/;

export function providerUiConfigured(options) {
  return Boolean(options?.providerDir && options?.providerStateDir);
}
function indexFile(options) { return path.join(options.providerDir, 'providers.json'); }
function readIndex(options) {
  try {
    const value = JSON.parse(readFileSync(indexFile(options), 'utf8'));
    return value && typeof value === 'object' ? value : { schemaVersion: 1, activeId: null, providers: [] };
  } catch { return { schemaVersion: 1, activeId: null, providers: [] }; }
}
function writeIndex(options, value) {
  fs.mkdirSync(options.providerDir, { recursive: true, mode: 0o700 });
  fs.chmodSync(options.providerDir, 0o700);
  const file = indexFile(options);
  const temp = file + '.tmp-' + process.pid;
  fs.writeFileSync(temp, JSON.stringify(value, null, 2) + '\n', { mode: 0o600 });
  fs.renameSync(temp, file); fs.chmodSync(file, 0o600);
}
function safeBase(value) {
  if (typeof value !== 'string' || value.length > 512) throw Object.assign(new Error('invalid base URL'), { code: 'BASE_URL_INVALID', status: 400 });
  let url; try { url = new URL(value); } catch { throw Object.assign(new Error('invalid base URL'), { code: 'BASE_URL_INVALID', status: 400 }); }
  if (!['http:', 'https:'].includes(url.protocol) || !url.hostname || url.username || url.password || url.search || url.hash) throw Object.assign(new Error('invalid base URL'), { code: 'BASE_URL_INVALID', status: 400 });
  if (url.protocol === 'http:' && !['127.0.0.1', 'localhost', '::1', '[::1]'].includes(url.hostname)) throw Object.assign(new Error('loopback http required'), { code: 'BASE_URL_INVALID', status: 400 });
  return value;
}
export function listProviders(options) {
  const sessionKeys = options.sessionKeys ?? defaultSessionKeys;
  const index = readIndex(options);
  return { ok: true, activeId: index.activeId ?? null, providers: index.providers.map((item) => ({ ...item, credentialSet: sessionKeys.has(item.id) })) };
}
export function saveProvider(options, body) {
  const sessionKeys = options.sessionKeys ?? defaultSessionKeys;
  if (!body || typeof body !== 'object') throw Object.assign(new Error('invalid provider'), { code: 'INVALID_PROVIDER', status: 400 });
  const name = typeof body.name === 'string' && body.name.trim() ? body.name.trim().slice(0, 80) : '';
  const model = typeof body.model === 'string' && MODEL_RE.test(body.model) ? body.model : '';
  const envName = body.credentialEnv === 'ANTHROPIC_API_KEY' ? 'ANTHROPIC_API_KEY' : body.credentialEnv === 'ANTHROPIC_AUTH_TOKEN' || body.credentialEnv === undefined || body.credentialEnv === '' ? 'ANTHROPIC_AUTH_TOKEN' : null;
  if (!envName) throw Object.assign(new Error('credential environment must be ANTHROPIC_AUTH_TOKEN or ANTHROPIC_API_KEY'), { code: 'CREDENTIAL_ENV_INVALID', status: 400 });
  const baseUrl = safeBase(body.baseUrl);
  if (!name || !model) throw Object.assign(new Error('name and model are required'), { code: 'INVALID_PROVIDER', status: 400 });
  const id = (typeof body.id === 'string' && ID_RE.test(body.id) ? body.id : 'provider-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 7));
  const index = readIndex(options);
  const old = index.providers.find((item) => item.id === id);
  if (old && old.credentialEnv !== envName) sessionKeys.delete(id);
  const profile = { id, name, baseUrl, model, credentialEnv: envName };
  const dir = path.join(options.providerDir, 'profiles'); fs.mkdirSync(dir, { recursive: true, mode: 0o700 }); fs.chmodSync(dir, 0o700);
  const profilePath = path.join(dir, id + '.json');
  fs.writeFileSync(profilePath, JSON.stringify({ schemaVersion: 1, id, name, engine: 'claude-code', providerId: id,
    providerName: name, model, modelMatch: 'exact', allowedModels: [model], env: { ANTHROPIC_BASE_URL: baseUrl, [envName]: '${' + envName + '}' } }, null, 2) + '\n', { mode: 0o600 });
  fs.chmodSync(profilePath, 0o600);
  if (typeof body.credential === 'string' && body.credential) sessionKeys.set(id, body.credential);
  else if (body.clearCredential === true) sessionKeys.delete(id);
  index.providers = index.providers.filter((item) => item.id !== id).concat(profile);
  if (!index.activeId || body.activate === true) index.activeId = id;
  writeIndex(options, index);
  return { ok: true, provider: { ...profile, credentialSet: sessionKeys.has(id) }, activeId: index.activeId };
}
export function removeProvider(options, id) {
  if (!ID_RE.test(id)) throw new Error('INVALID_PROVIDER');
  const index = readIndex(options);
  index.providers = index.providers.filter(item => item.id !== id);
  if (index.activeId === id) index.activeId = null;
  writeIndex(options, index);
  (options.sessionKeys ?? defaultSessionKeys).delete(id);
  fs.rmSync(path.join(options.providerDir, 'profiles', id + '.json'), { force: true });
}
export function activateProvider(options, id) {
  const index = readIndex(options);
  if (!index.providers.some((item) => item.id === id)) throw Object.assign(new Error('provider not found'), { code: 'PROVIDER_NOT_FOUND', status: 404 });
  index.activeId = id; writeIndex(options, index); return { ok: true, activeId: id };
}
export async function testProvider(options, id, prompt) {
  const sessionKeys = options.sessionKeys ?? defaultSessionKeys;
  const index = readIndex(options);
  const provider = index.providers.find((item) => item.id === id);
  if (!provider) throw Object.assign(new Error('provider not found'), { code: 'PROVIDER_NOT_FOUND', status: 404 });
  if (typeof prompt !== 'string' || !prompt.trim() || prompt.length > 4000) throw Object.assign(new Error('invalid prompt'), { code: 'INVALID_PROMPT' });
  fs.mkdirSync(options.providerStateDir, { recursive: true, mode: 0o700 }); fs.chmodSync(options.providerStateDir, 0o700);
  const runDir = fs.mkdtempSync(path.join(options.providerStateDir, 'run-')); fs.chmodSync(runDir, 0o700);
  const promptFile = path.join(runDir, 'prompt.txt'); fs.writeFileSync(promptFile, prompt.trim() + '\n', { mode: 0o600 });
  const env = { ...(options.providerEnv ?? process.env) };
  if (sessionKeys.has(id)) env[provider.credentialEnv] = sessionKeys.get(id);
  try {
    const result = await execFileAsync(options.providerPython || 'python3', [options.providerCli,
      'launch', '--config-dir', path.join(options.providerDir, 'profiles'), '--profile', id,
      '--state-dir', path.join(runDir, 'state'), '--prompt-file', promptFile, '--timeout', '120',
      '--max-budget-usd', '0.2', '--max-retries', '0'], { cwd: path.resolve(HERE, '..', '..'), env, timeout: 180_000, maxBuffer: 512 * 1024 });
    const payload = JSON.parse(String(result.stdout));
    return { ok: true, providerId: id, model: payload.selection?.model, result: { text: payload.result?.text, modelIdentity: payload.result?.modelIdentity, usage: payload.result?.usage, costUsd: payload.result?.costUsd, sessionId: payload.result?.sessionId } };
  } catch (error) {
    let detail = null; try { const parsed = JSON.parse(String(error?.stderr || '').trim()); detail = parsed?.error || null; } catch { detail = null; }
    const failure = new Error(detail?.message || 'provider connection failed'); failure.status = 502; failure.code = detail?.code || 'PROVIDER_TEST_FAILED'; throw failure;
  } finally { try { fs.rmSync(runDir, { recursive: true, force: true }); } catch {} }
}
