/**
 * Read-only delivery projection and reviewer decisions for the original Web.
 *
 * The preview.4 worktree backend is a fixed CLI. The Host lists deliveries from
 * the selfhost SQLite DB, reads show/diff through the CLI, and submits a review
 * with the signed-in user's own account token (written to a transient 0600 file
 * and removed) so the CLI's existing reviewer grant/control_reviewers check is
 * the authority. No token or worktree credential is returned to the page.
 */
import { execFile } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { randomUUID } from 'node:crypto';
import { DatabaseSync } from 'node:sqlite';

const DECISIONS = new Set(['accepted', 'needs_changes', 'rejected']);
let exitCleanupInstalled = false;

/** Remove token dirs left by dead Host processes; install a graceful-exit cleanup once. */
export function cleanupStaleTokens(profile) {
  const root = path.join(profile, 'original-web', 'worktree-tokens');
  try {
    fs.mkdirSync(root, { recursive: true, mode: 0o700 });
    for (const entry of fs.readdirSync(root)) {
      if (entry === String(process.pid)) continue;
      const pid = Number(entry);
      if (!Number.isInteger(pid) || !fs.existsSync('/proc/' + pid)) {
        fs.rmSync(path.join(root, entry), { recursive: true, force: true });
      }
    }
    if (!exitCleanupInstalled) {
      exitCleanupInstalled = true;
      process.once('exit', () => {
        try {
          fs.rmSync(path.join(root, String(process.pid)), { recursive: true, force: true });
        } catch { /* exiting */ }
      });
    }
  } catch { /* cleanup is best-effort; the caller still has its own finally */ }
}

function baseEnv() {
  return Object.fromEntries(['PATH', 'HOME', 'LANG', 'LC_ALL', 'TZ', 'TMPDIR']
    .filter((key) => process.env[key]).map((key) => [key, process.env[key]]));
}

function runCli({ python, cli, db, args, env, timeout = 60000 }) {
  return new Promise((resolve, reject) => {
    execFile(python, [cli, '--db', db, ...args], {
      env, cwd: path.dirname(cli), timeout, maxBuffer: 4 * 1024 * 1024,
    }, (error, stdout, stderr) => {
      if (error) {
        let payload = null;
        try { payload = JSON.parse(stdout.trim()); } catch { /* non-JSON failure */ }
        const failure = new Error(payload?.error?.code || 'WORKTREE_CLI_FAILED');
        failure.code = payload?.error?.code || null;
        failure.status = Number.isInteger(error.code) ? error.code : null;
        failure.stderr = String(stderr || '').slice(0, 400);
        reject(failure);
        return;
      }
      try { resolve(JSON.parse(stdout.trim())); }
      catch { reject(new Error('WORKTREE_CLI_INVALID_JSON')); }
    });
  });
}

export function listDeliveries(dbPath, roomIds) {
  const rooms = [...new Set((Array.isArray(roomIds) ? roomIds : []).filter(Boolean))];
  if (rooms.length === 0) return [];
  const database = new DatabaseSync(dbPath, { readOnly: true });
  try {
    const placeholders = rooms.map(() => '?').join(',');
    const rows = database.prepare(`SELECT delivery,project,room,repo,base_commit,head_commit,
      branch,state,developer,developer_name,lead,lead_name,created,updated
      FROM worktree_deliveries WHERE room IN (${placeholders}) AND state='open'
      ORDER BY created DESC`).all(...rooms);
    return rows.map((row) => ({
      delivery: row.delivery, projectId: row.project, roomId: row.room, repo: row.repo,
      baseCommit: row.base_commit, headCommit: row.head_commit, branch: row.branch,
      state: row.state, developerId: row.developer, developerName: row.developer_name,
      leadName: row.lead_name, createdAt: row.created, updatedAt: row.updated,
    }));
  } finally { database.close(); }
}

export function deliveryRoom(dbPath, delivery) {
  const database = new DatabaseSync(dbPath, { readOnly: true });
  try {
    const row = database.prepare('SELECT room,state FROM worktree_deliveries WHERE delivery=?')
      .get(delivery);
    return row ? { room: row.room, state: row.state } : null;
  } finally { database.close(); }
}

export async function deliveryDetail({ python, cli, db, delivery }) {
  const shown = await runCli({ python, cli, db, env: baseEnv(), args: ['show', delivery] });
  return shown;
}

export async function submitReview({ python, cli, db, profile, accessToken, delivery,
  decision, note, expectCommit }) {
  if (!DECISIONS.has(decision)) return { ok: false, errorCode: 'INVALID_PARAMS' };
  const text = typeof note === 'string' ? note.trim() : '';
  if (!text || text.length > 8000) return { ok: false, errorCode: 'INVALID_PARAMS' };
  if (typeof expectCommit !== 'string' || !/^[0-9a-f]{7,64}$/i.test(expectCommit))
    return { ok: false, errorCode: 'INVALID_PARAMS' };
  cleanupStaleTokens(profile);
  const tokenRoot = path.join(profile, 'original-web', 'worktree-tokens');
  const tokenDir = path.join(tokenRoot, String(process.pid));
  fs.mkdirSync(tokenDir, { recursive: true, mode: 0o700 });
  const tokenFile = path.join(tokenDir, randomUUID() + '.tmp');
  fs.writeFileSync(tokenFile, accessToken, { mode: 0o600 });
  try {
    return await runCli({ python, cli, db, env: baseEnv(),
      args: ['review', delivery, '--decision', decision, '--note', text,
        '--reviewer-token-file', tokenFile, '--expect-commit', expectCommit, '--require-room-member'] });
  } catch (error) {
    return { ok: false, errorCode: error.code || 'REVIEW_FAILED' };
  } finally {
    try { fs.unlinkSync(tokenFile); } catch {}
    try {
      if (fs.readdirSync(tokenDir).length === 0) fs.rmdirSync(tokenDir);
    } catch { /* a concurrent review may still own the dir */ }
  }
}
