/**
 * Dedicated M08 model information / route / health page for the selfhost Web shell.
 *
 * This module intentionally knows nothing about tasks, media, chat history or
 * the original renderer.  It renders only the already-projected model catalog
 * and a fixed, operator-supplied explicit auxiliary chain.  Credentials stay
 * in the server process and are never sent to the browser.
 */
import { readFileSync } from 'node:fs';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';

const HERE = path.dirname(fileURLToPath(import.meta.url));
export const MODEL_PAGE = path.join(HERE, 'model-health.html');
const execFileAsync = promisify(execFile);

export function modelUiConfigured(options) {
  return Boolean(options?.modelCatalog && options?.modelProviderModels
    && options?.modelConfigDir && options?.modelProfile && options?.modelChain
    && options?.modelStateDir);
}

function cli(options) {
  return options.modelCli || path.resolve(HERE, '..', 'models', 'model_cli.py');
}

function catalogArgs(options) {
  const args = [cli(options), 'catalog', '--catalog', options.modelCatalog,
    '--provider-models', options.modelProviderModels];
  if (options.modelHealth) args.push('--health', options.modelHealth);
  if (options.modelDisabled) args.push('--disabled', options.modelDisabled);
  if (options.modelPrices) args.push('--prices', options.modelPrices);
  return args;
}

async function run(args, options) {
  const result = await execFileAsync(options.modelPython || 'python3', args, {
    cwd: path.resolve(HERE, '..', '..'),
    env: process.env,
    timeout: 180_000,
    maxBuffer: 512 * 1024,
  });
  return JSON.parse(String(result.stdout));
}

export async function modelCatalog(options) {
  const payload = await run(catalogArgs(options), options);
  let chain = null;
  try {
    const document = JSON.parse(readFileSync(options.modelChain, 'utf8'));
    chain = Array.isArray(document) ? document : document?.models;
  } catch {
    chain = null;
  }
  return {
    ok: true,
    catalog: payload,
    chain: Array.isArray(chain) ? chain : [],
    explicitChain: true,
  };
}

export async function modelExecute(options, prompt) {
  if (typeof prompt !== 'string' || !prompt.trim() || prompt.length > 4000) {
    throw Object.assign(new Error('invalid prompt'), { status: 400, code: 'INVALID_PROMPT' });
  }
  fs.mkdirSync(options.modelStateDir, { recursive: true, mode: 0o700 });
  fs.chmodSync(options.modelStateDir, 0o700);
  const runDir = fs.mkdtempSync(path.join(options.modelStateDir, 'web-run-'));
  fs.chmodSync(runDir, 0o700);
  const promptFile = path.join(runDir, 'prompt.txt');
  fs.writeFileSync(promptFile, prompt.trim() + '\n', { mode: 0o600 });
  const args = [
    cli(options), 'auxiliary', '--execute',
    '--config-dir', options.modelConfigDir,
    '--profile', options.modelProfile,
    '--state-dir', path.join(runDir, 'state'),
    '--prompt-file', promptFile,
    '--chain', options.modelChain,
    '--catalog', options.modelCatalog,
    '--provider-models', options.modelProviderModels,
    ...(options.modelHealth ? ['--health', options.modelHealth] : []),
    ...(options.modelDisabled ? ['--disabled', options.modelDisabled] : []),
    ...(options.modelPrices ? ['--prices', options.modelPrices] : []),
    '--requested-effort', options.modelRequestedEffort || 'high',
    '--timeout', '120',
    '--max-budget-usd', '0.2',
    '--max-retries', '0',
  ];
  try {
    const result = await run(args, options);
    const execution = result.execution?.result || null;
    return {
      ok: true,
      route: {
        identity: result.identity, model: result.model, modelName: result.modelName,
        effort: result.effort, efforts: result.efforts,
        contextWindow: result.contextWindow, maxOutputTokens: result.maxOutputTokens,
        health: result.health, effortAdaptation: result.effortAdaptation,
      },
      attempts: result.attempts,
      execution: execution ? {
        text: execution.text, sessionId: execution.sessionId, costUsd: execution.costUsd,
        usage: execution.usage, toolCalls: execution.toolCalls,
        credentialOccurrences: execution.artifacts?.credentialOccurrences ?? null,
      } : null,
    };
  } catch (error) {
    let detail = null;
    try {
      const parsed = JSON.parse(String(error?.stderr || '').trim());
      detail = parsed?.error || null;
    } catch {
      detail = null;
    }
    const failure = new Error(detail?.message || 'model auxiliary execution failed');
    failure.status = 502;
    failure.code = detail?.code || 'MODEL_EXECUTION_FAILED';
    throw failure;
  } finally {
    try { fs.rmSync(runDir, { recursive: true, force: true }); } catch { /* bounded cleanup */ }
  }
}
