import fs from 'node:fs';
import path from 'node:path';

/**
 * Read-only, account-scoped projection of operator partner→runner associations.
 *
 * `queryGrant` is the only authority for grant state; it returns null when the exact
 * grant id is missing and throws when it cannot be checked. A link is runnable only
 * when the project, bot, owner, approval, expiry, approved model, runner index/config
 * and the live process identity all still match. Nothing here can grant or revoke.
 */
export function procStartTime(pid) {
  try {
    const stat = fs.readFileSync('/proc/' + String(pid) + '/stat', 'utf8');
    const rest = stat.slice(stat.lastIndexOf(') ') + 2).split(' ');
    return rest[0] === 'Z' || rest[0] === 'X' ? null : rest[19];
  } catch {
    return null;
  }
}

export function procArgv(pid) {
  try {
    return fs
      .readFileSync('/proc/' + String(pid) + '/cmdline')
      .toString('utf8')
      .split('\0')
      .filter(Boolean);
  } catch {
    return null;
  }
}

function runnerIdentity(pid, startTime, configPath) {
  if (!Number.isInteger(pid) || pid <= 0 || !configPath) return 'mismatch';
  const current = procStartTime(pid);
  if (current === null) return 'not-running';
  if (!startTime || current !== String(startTime)) return 'mismatch';
  const argv = procArgv(pid);
  if (!argv) return 'mismatch';
  const positions = argv.map((value, index) => (value === '--config' ? index : -1)).filter((i) => i >= 0);
  if (positions.length !== 1 || positions[0] + 1 >= argv.length) return 'mismatch';
  try {
    return path.resolve(argv[positions[0] + 1]) === path.resolve(configPath) ? 'ok' : 'mismatch';
  } catch {
    return 'mismatch';
  }
}

export const GRANT_QUERY_SQL =
  'SELECT g.id AS grantId, g.project AS projectId, g.bot AS botId, ' +
  '(g.token_hash IS NOT NULL) AS active, g.expires AS expiresAt, ' +
  'p.owner AS ownerAccountId, a.kind AS actorKind, ' +
  '(SELECT 1 FROM control_bots c WHERE c.project=g.project AND c.bot=g.bot) AS approved ' +
  'FROM runner_grants g JOIN control_projects p ON p.id=g.project ' +
  'JOIN actors a ON a.id=g.bot WHERE g.id=?';

const LINK_COMMAND = (profile, actorId) =>
  'python3 selfhost/deploy/original-web.py link-partner --profile ' + profile +
  ' --partner-actor ' + actorId;
const STATUS_COMMAND = (profile) =>
  'python3 selfhost/deploy/original-web.py status --profile ' + profile;

export function computePartnerExecutions({
  actors,
  links,
  statuses,
  accountId,
  expectedProjectId,
  approvedModel,
  profile = '<profile>',
  queryGrant,
  nowSeconds = Math.floor(Date.now() / 1000),
}) {
  const linkRows = Array.isArray(links?.links) ? links.links : [];
  const runnerRows = statuses && typeof statuses === 'object' && statuses.runners
    ? statuses.runners
    : {};
  const executions = {};
  for (const actor of Array.isArray(actors) ? actors : []) {
    if (!actor || actor.kind !== 'bot') continue;
    const link = linkRows.find(
      (row) => row && row.actorId === actor.id && row.ownerAccountId === accountId,
    );
    if (!link) {
      executions[actor.id] = {
        state: 'needs-config',
        reason: 'operator-link-required',
        command: LINK_COMMAND(profile, actor.id),
      };
      continue;
    }
    const base = {
      model: link.model || null,
      runnerIndex: link.runnerIndex ?? null,
      grantId: link.grantId || null,
    };
    const needs = (reason, command, extra = {}) => ({
      state: 'needs-config',
      reason,
      command,
      ...base,
      ...extra,
    });
    if (!link.grantId || !link.configPath) {
      executions[actor.id] = needs('legacy-link-reconfirm', LINK_COMMAND(profile, actor.id));
      continue;
    }
    if (expectedProjectId && link.projectId !== expectedProjectId) {
      executions[actor.id] = needs('project-mismatch', STATUS_COMMAND(profile));
      continue;
    }
    if (approvedModel && link.model !== approvedModel) {
      executions[actor.id] = {
        state: 'model-mismatch',
        reason: 'approved-model-mismatch',
        command: LINK_COMMAND(profile, actor.id),
        ...base,
      };
      continue;
    }
    let grant;
    try {
      grant = queryGrant(link.grantId);
    } catch {
      executions[actor.id] = needs('grant-check-unavailable', STATUS_COMMAND(profile));
      continue;
    }
    if (!grant) {
      executions[actor.id] = needs('grant-missing', LINK_COMMAND(profile, actor.id));
      continue;
    }
    if (expectedProjectId && grant.projectId !== expectedProjectId) {
      executions[actor.id] = needs('grant-project-mismatch', STATUS_COMMAND(profile));
      continue;
    }
    if (grant.botId !== actor.id) {
      executions[actor.id] = needs('grant-bot-mismatch', STATUS_COMMAND(profile));
      continue;
    }
    if (grant.ownerAccountId !== accountId) {
      executions[actor.id] = needs('account-scope-mismatch', STATUS_COMMAND(profile));
      continue;
    }
    if (!grant.approved || grant.actorKind !== 'bot') {
      executions[actor.id] = needs('grant-unapproved', LINK_COMMAND(profile, actor.id));
      continue;
    }
    if (!grant.active) {
      executions[actor.id] = {
        state: 'revoked',
        reason: 'grant-revoked',
        command: LINK_COMMAND(profile, actor.id),
        ...base,
      };
      continue;
    }
    if (!(Number(grant.expiresAt) > nowSeconds)) {
      executions[actor.id] = {
        state: 'expired',
        reason: 'grant-expired',
        command: LINK_COMMAND(profile, actor.id),
        ...base,
      };
      continue;
    }
    const runner = runnerRows[actor.id];
    if (!runner) {
      executions[actor.id] = {
        state: 'runner-offline',
        reason: 'process-not-running',
        command: STATUS_COMMAND(profile),
        ...base,
      };
      continue;
    }
    const identity = runnerIdentity(runner.pid, runner.startTime, link.configPath);
    if (identity !== 'ok') {
      executions[actor.id] = {
        state: 'runner-offline',
        reason: identity === 'not-running' ? 'process-not-running' : 'process-identity-unverified',
        command: STATUS_COMMAND(profile),
        ...base,
      };
      continue;
    }
    if (
      runner.runnerIndex !== link.runnerIndex ||
      runner.model !== link.model ||
      runner.grantId !== link.grantId ||
      (runner.configPath && path.resolve(runner.configPath) !== path.resolve(link.configPath))
    ) {
      executions[actor.id] = {
        state: 'runner-offline',
        reason: 'runner-record-mismatch',
        command: STATUS_COMMAND(profile),
        ...base,
      };
      continue;
    }
    executions[actor.id] = { state: 'runnable', ...base };
  }
  return { ok: true, executions };
}
