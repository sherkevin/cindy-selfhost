/** M07 local credit, gift-card and balance panel for the preview Web shell. */
import fs from 'node:fs';
import path from 'node:path';
import { execFile } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
const HERE = path.dirname(fileURLToPath(import.meta.url));
export const BILLING_PAGE = path.join(HERE, 'billing.html');
const execFileAsync = promisify(execFile);

export function billingUiConfigured(options) {
  return Boolean(options?.billingDir);
}

function cli(options) {
  return options.billingCli || path.resolve(HERE, '..', 'models', 'billing_ledger_cli.py');
}

function ledger(options) {
  return path.join(options.billingDir, 'billing.sqlite');
}

async function run(options, args) {
  const result = await execFileAsync(
    options.billingPython || 'python3',
    [cli(options), ...args, '--ledger', ledger(options)],
    {
      cwd: path.resolve(HERE, '..', '..'),
      env: process.env,
      timeout: 120000,
      maxBuffer: 1024 * 1024,
    },
  );
  return JSON.parse(String(result.stdout));
}

function account(value) {
  if (typeof value !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}$/.test(value)) {
    throw Object.assign(new Error('invalid account'), { code: 'INVALID_ACCOUNT', status: 400 });
  }
  return value;
}

export async function billingBalance(options, accountId) {
  return { ok: true, ...(await run(options, ['balance', '--account', account(accountId)])) };
}

export async function billingUsage(options, accountId) {
  return { ok: true, ...(await run(options, ['usage', '--account', account(accountId)])) };
}

export async function billingEntries(options, accountId, query = {}) {
  const limit = Math.max(1, Math.min(1000, Number(query.limit) || 100));
  return { ok: true, ...(await run(options, ['entries', '--account', account(accountId), '--limit', String(limit)])) };
}

export async function previewGiftCard(options, code, accountId) {
  if (typeof code !== 'string' || !code.trim()) {
    throw Object.assign(new Error('invalid code'), { code: 'GIFT_CARD_NOT_FOUND', status: 404 });
  }
  const args = ['preview', '--code', code];
  if (accountId) args.push('--account', account(accountId));
  return run(options, args);
}

export async function redeemGiftCard(options, code, accountId) {
  if (typeof code !== 'string' || !code.trim()) {
    throw Object.assign(new Error('invalid code'), { code: 'GIFT_CARD_NOT_FOUND', status: 404 });
  }
  fs.mkdirSync(options.billingDir, { recursive: true, mode: 0o700 });
  fs.chmodSync(options.billingDir, 0o700);
  return run(options, ['redeem', '--code', code, '--account', account(accountId)]);
}

/** Convert a CLI stderr error document into a stable HTTP-shaped error. */
export function billingError(error) {
  try {
    const document = JSON.parse(String(error?.stderr ?? ''));
    const stable = document?.error;
    if (stable && typeof stable.code === 'string') {
      return Object.assign(new Error(stable.message || stable.code), {
        code: stable.code,
        status: Number.isInteger(stable.status) ? stable.status : 400,
      });
    }
  } catch {
    // Not a structured CLI error; fall through to a stable generic code.
  }
  return Object.assign(new Error('billing ledger request failed'), {
    code: 'BILLING_UNAVAILABLE',
    status: 502,
  });
}
