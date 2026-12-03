/** S08 usage/cost and model price panel for the existing preview Web shell. */
import { readFileSync } from 'node:fs';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
const HERE = path.dirname(fileURLToPath(import.meta.url));
export const USAGE_PAGE = path.join(HERE, 'usage-price.html');
const execFileAsync = promisify(execFile);
export function usageUiConfigured(options) { return Boolean(options?.usageDir); }
function cli(options) { return options.usageCli || path.resolve(HERE, '..', 'models', 'usage_ledger_cli.py'); }
function ledger(options) { return path.join(options.usageDir, 'ledger.sqlite'); }
async function run(options, args) {
  const result = await execFileAsync(options.usagePython || 'python3', [cli(options), ...args, '--ledger', ledger(options)], { cwd: path.resolve(HERE, '..', '..'), env: process.env, timeout: 120000, maxBuffer: 1024 * 1024 });
  return JSON.parse(String(result.stdout));
}
export async function usageList(options, query = {}) {
  const args = ['list', '--limit', String(Math.max(1, Math.min(1000, Number(query.limit) || 500)))];
  for (const [key, flag] of [['account', '--account'], ['partner', '--partner'], ['project', '--project'], ['task', '--task'], ['model', '--model'], ['engine', '--engine'], ['currency', '--currency'], ['day', '--day']]) {
    if (typeof query[key] === 'string' && query[key]) args.push(flag, query[key]);
  }
  return { ok: true, ...(await run(options, args)) };
}
export async function usageSummary(options, query = {}) {
  const args = ['summary'];
  for (const [key, flag] of [['account', '--account'], ['partner', '--partner'], ['project', '--project'], ['task', '--task'], ['model', '--model'], ['engine', '--engine'], ['currency', '--currency'], ['day', '--day']]) {
    if (typeof query[key] === 'string' && query[key]) args.push(flag, query[key]);
  }
  return { ok: true, ...(await run(options, args)) };
}
export async function usagePrices(options) { return { ok: true, ...(await run(options, ['prices'])) }; }
export async function importUsage(options, body) {
  if (!body || typeof body !== 'object') throw Object.assign(new Error('invalid receipt'), { code: 'RECEIPT_INVALID', status: 400 });
  const receipt = body.receipt ?? body;
  if (!receipt || typeof receipt !== 'object') throw Object.assign(new Error('invalid receipt'), { code: 'RECEIPT_INVALID', status: 400 });
  fs.mkdirSync(options.usageDir, { recursive: true, mode: 0o700 }); fs.chmodSync(options.usageDir, 0o700);
  const dir = fs.mkdtempSync(path.join(options.usageDir, 'import-')); fs.chmodSync(dir, 0o700);
  const file = path.join(dir, 'receipt.json'); fs.writeFileSync(file, JSON.stringify(receipt) + '\n', { mode: 0o600 });
  const args = ['import', '--receipt', file];
  const price = options.usagePrices || path.join(options.usageDir, 'prices.json');
  if (fs.existsSync(price)) args.push('--price', price);
  for (const [key, flag] of [['account', '--account'], ['partner', '--partner'], ['project', '--project'], ['task', '--task'], ['round', '--round'], ['engine', '--engine'], ['provider', '--provider'], ['model', '--model'], ['receipt_id', '--receipt-id']]) {
    const value = body.fallback?.[key];
    if (typeof value === 'string' && value) args.push(flag, value);
  }
  try { return { ok: true, ...(await run(options, args)) }; }
  finally { try { fs.rmSync(dir, { recursive: true, force: true }); } catch {} }
}
