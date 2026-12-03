import WebSocket from 'ws';
import { createHash, randomUUID } from 'node:crypto';
import path from 'node:path';
import { CindyAuthClient } from '@cindy/auth-client';
import { mapMembershipToAuthUser } from '../../desktop/src/shared/authUser.ts';
import fs from 'node:fs';
import { readSidebarSettings, writeSidebarSettings } from './profile-settings.mjs';
import { groupAction } from './selfhost-web-groups.mjs';
import { readSelfhostBotCatalog } from './selfhost-web-catalog.mjs';
import { computePartnerExecutions, GRANT_QUERY_SQL } from './selfhost-web-partner-status.mjs';
import { accountState, applyPatch, buildTasks, parseTaskId, rememberOperation, staleReplay, validatePatch } from './selfhost-web-inbox.mjs';
import { buildExportPackage, buildSearchResponse, validateImportPackage } from './selfhost-web-history.mjs';
import { runImport } from './selfhost-web-import.mjs';
import { cleanupStaleTokens, deliveryDetail, deliveryRoom, listDeliveries, submitReview } from './selfhost-web-worktree.mjs';
import {
  createProjectRecord, deleteProjectAlias, ensureRoomProject, listProjectAliases,
  loadProjectStore, projectForRoom, projectInfoSnapshot, selfhostProjectRoot,
  setProjectAlias, updateProjectInfo,
} from './selfhost-web-projects.mjs';
import { executeTaskTags } from './selfhost-web-tags.mjs';

let inboxTail = Promise.resolve();
let importTail = Promise.resolve();
function withImportLock(run) {
  const job = importTail.then(run, run);
  importTail = job.catch(() => {});
  return job;
}
function inboxStatePath() {
  const profile = process.env.CINDY_SELFHOST_PROFILE_DIR;
  return profile ? profile + '/original-web/inbox.json' : null;
}
function readInboxState() {
  const file = inboxStatePath();
  if (!file) throw new Error('Selfhost profile is required for the task inbox');
  try {
    const value = JSON.parse(fs.readFileSync(file, 'utf8'));
    if (!value || typeof value.accounts !== 'object' || !value.accounts || Array.isArray(value.accounts))
      throw new Error('Invalid task inbox file');
    return value;
  } catch (error) {
    if (error.code === 'ENOENT') return { schemaVersion: 1, accounts: {} };
    throw error;
  }
}
function writeInboxState(value) {
  const file = inboxStatePath();
  if (!file) return;
  fs.mkdirSync(file.slice(0, file.lastIndexOf('/')), { recursive: true, mode: 0o700 });
  const temporary = file + '.' + process.pid + '.' + Date.now() + '.tmp';
  fs.writeFileSync(temporary, JSON.stringify(value, null, 2) + '\n', { mode: 0o600 });
  fs.renameSync(temporary, file);
}
function withInboxLock(run) {
  const job = inboxTail.then(run, run);
  inboxTail = job.catch(() => {});
  return job;
}

function projectStoreFor(accountId) {
  const profile = process.env.CINDY_SELFHOST_PROFILE_DIR;
  if (!profile) throw new Error('PROJECT_STORE_UNAVAILABLE');
  return loadProjectStore(profile, accountId);
}

function ensureProjects(store, groups) {
  for (const room of Array.isArray(groups) ? groups : []) {
    if (room && typeof room.id === 'string') ensureRoomProject(store, room.id, String(room.name || 'Project'));
  }
  return new Map((Array.isArray(groups) ? groups : []).map((room) => [room.id, projectForRoom(store, room.id)]));
}

async function roomsForProjectStore(request) {
  const rooms = [];
  let after = '';
  for (;;) {
    const page = await request('/v1/conversations?limit=100&after=' + encodeURIComponent(after));
    if (!Array.isArray(page)) break;
    rooms.push(...page);
    if (page.length < 100) break;
    const next = page.at(-1)?.id;
    if (!next || next === after) break;
    after = next;
  }
  return rooms;
}

let grantDbPromise;
/** Lazy read-only handle to the selfhost DB; null means grant state cannot be checked. */
function selfhostGrantDb() {
  if (!grantDbPromise) {
    grantDbPromise = import('node:sqlite')
      .then(({ DatabaseSync }) => {
        const file = process.env.CINDY_SELFHOST_DB;
        return file ? new DatabaseSync(file, { readOnly: true }) : null;
      })
      .catch(() => null);
  }
  return grantDbPromise;
}

/** Credentials stay with one paired browser for the lifetime of the Host process. */
export function createSelfhostWeb(
  baseValue,
  region = 'global',
  fetchImpl = globalThis.fetch,
) {
  if (!baseValue) return null;
  const base = new URL(baseValue);
  if (
    base.protocol !== 'https:' ||
    base.username ||
    base.password ||
    base.search ||
    base.hash ||
    base.pathname !== '/'
  )
    throw new Error('CINDY_SELFHOST_WEB_ORIGIN must be an HTTPS origin');
  const sessions = new Map();
  function record(caller) {
    let session = sessions.get(caller);
    if (!session) {
      const deviceId = randomUUID();
      session = {
        deviceId,
        watches: new Set(),
        flow: null,
        pair: null,
        generation: 0,
        tail: Promise.resolve(),
        client: new CindyAuthClient({
          baseUrl: base.origin,
          region,
          deviceId,
          clientType: 'web',
          fetch: (url, options) =>
            fetchImpl(url, {
              ...options,
              redirect: 'error',
              signal: AbortSignal.timeout(8000),
            }),
        }),
      };
      sessions.set(caller, session);
    }
    return session;
  }
  function view(s) {
    const user = s.pair ? mapMembershipToAuthUser(s.pair.membership) : null;
    return {
      user,
      authenticated: !!user,
      isAuthenticated: !!user,
      canEnterApp: !!user,
      dataOwnerId: user?.id ?? null,
      // The paired account and the native desktop owner are independent.
      ...(user && process.env.CINDY_HOST_DATA_DIR ? {
        sidebar: s.sidebar ??= readSidebarSettings({ dataDir: process.env.CINDY_HOST_DATA_DIR, ownerId: user.id }),
      } : {}),
      owner: user?.id ?? null,
      ownerGeneration: s.generation,
      mode: user ? 'cloud' : 'signed-out',
      realm: region,
      deviceId: s.deviceId,
      isCanary: false,
      hasAccountDeletionReceipt: false,
      accountDeletionRestored: false,
    };
  }
  function clearAccount(s) {
    for (const close of s.watches) close();
    s.pair = null;
    s.sidebar = null;
    s.flow = null;
    s.generation++;
  }
  async function call(s, action, args) {
    if (action === 'state') {
      if (s.pair) {
        try {
          await s.client.getMe(s.pair.accessToken);
        } catch (error) {
          if (error?.statusCode !== 401) throw error;
          try {
            s.pair = await s.client.refresh(s.pair.refreshToken);
          } catch (error) {
            if (error?.statusCode !== 401) throw error;
            clearAccount(s);
          }
        }
      }
      return view(s);
    }
    if (action === 'loginState') {
      if (!s.flow)
        s.flow = {
          step: 'identifier',
          providers: await s.client.getProviders(),
        };
      return { success: true, state: s.flow };
    }
    if (action === 'login') {
      const input = args[0] || {};
      try {
        if (input.type === 'reset' || input.type === 'back') {
          s.flow = {
            step: 'identifier',
            providers: await s.client.getProviders(),
          };
        } else if (input.type === 'discover' || input.type === 'request-code') {
          const email = input.email || input.identifier;
          if (input.type === 'request-code' && input.kind !== 'email')
            throw new Error('NOT_SUPPORTED');
          if (input.type === 'discover') {
            const discovery = await s.client.discover(email);
            if (!discovery.some((m) => m.type === 'email_code'))
              throw new Error('NOT_SUPPORTED');
          }
          await s.client.requestCode('email', email);
          s.flow = {
            step: 'verification-code',
            kind: 'email',
            identifier: email,
          };
        } else if (
          input.type === 'verify-code' &&
          input.kind === 'email' &&
          s.flow?.step === 'verification-code' &&
          s.flow.identifier === input.identifier
        ) {
          const verified = await s.client.verifyCode(
            'email',
            input.identifier,
            input.code,
          );
          if (verified.status !== 'ok') throw new Error('NOT_SUPPORTED');
          if (s.pair) {
            await s.client.logout(verified.accessToken);
            throw new Error('ALREADY_SIGNED_IN');
          }
          s.pair = verified;
          s.generation++;
          s.flow = { step: 'completed', membership: s.pair.membership };
        } else throw new Error('NOT_SUPPORTED');
        return { success: true, state: s.flow };
      } catch (e) {
        return {
          success: false,
          code: e.code || 'LOGIN_ACTION_FAILED',
          state: s.flow,
        };
      }
    }
    if (action === 'logout') {
      for (const close of s.watches) close();
      if (s.pair) {
        try {
          await s.client.logout(s.pair.accessToken);
        } catch (error) {
          if (error?.statusCode !== 401) throw error;
          try {
            s.pair = await s.client.refresh(s.pair.refreshToken);
            await s.client.logout(s.pair.accessToken);
          } catch (refreshError) {
            if (refreshError?.statusCode !== 401) throw refreshError;
          }
        }
      }
      clearAccount(s);
      return { success: true };
    }
    if (!s.pair)
      throw Object.assign(new Error('Sign in required'), { status: 401 });
    if (action === 'sidebarSet') {
      const ownerId = s.pair.membership.id;
      const input = args[0];
      if (input?.ownerId !== ownerId) throw Object.assign(new Error('Account changed'), { status: 409 });
      const profile = { dataDir: process.env.CINDY_HOST_DATA_DIR, ownerId };
      const current = readSidebarSettings(profile);
      for (const key of ['hiddenProjectKeys', 'hiddenMainViewGhostIds']) {
        if (Array.isArray(input[key])) current[key] = input[key];
      }
      s.sidebar = writeSidebarSettings(profile, current);
      return s.sidebar;
    }
    if (action === 'modelCatalog') return readSelfhostBotCatalog();
    if (action === 'taskSearch' || action === 'taskExport' || action === 'taskImport') {
      const input = args?.[0] || {};
      const accountId = s.pair.membership.id;
      const listed = await groupAction('groups', [], s.pair.membership, request);
      if (!listed.ok) return listed;
      const groups = listed.groups || [];
      const state = readInboxState();
      const account = accountState(state, accountId);
      const projectStore = projectStoreFor(accountId);
      const projects = ensureProjects(projectStore, groups);
      const rows = buildTasks({ groups, accountId, projects,
                                approvedModel: process.env.CINDY_SELFHOST_APPROVED_MODEL || '',
                                state: account });
      if (action === 'taskSearch') {
        const query = typeof input.query === 'string' ? input.query : '';
        if (query.length > 500) return { ok: false, errorCode: 'INVALID_PARAMS' };
        try {
          return { ok: true, ...buildSearchResponse({ groups, rows, query,
            filters: input.filters || {}, limit: input.limit, sortBy: input.sortBy }) };
        } catch (error) {
          return { ok: false, errorCode: 'SEARCH_FAILED' };
        }
      }
      if (action === 'taskExport') {
        const task = rows.find((row) => row.id === input.taskId);
        const group = task ? groups.find((item) => item.id === task.roomId) : null;
        const pack = task && group ? buildExportPackage({ task, group }) : null;
        if (!pack) return { ok: false, errorCode: 'NOT_FOUND' };
        // A package carries the exact bytes its media blocks reference, so an import
        // elsewhere reproduces the same attachments instead of dangling ids.
        try {
          for (const message of pack.messages) {
            for (const attachment of message.attachments || []) {
              const meta = await request('/v1/conversations/' + group.id + '/media/'
                + attachment.mediaId);
              if (!meta || typeof meta.url !== 'string') return { ok: false, errorCode: 'EXPORT_ATTACHMENT_FAILED' };
              const bytes = await fetchImpl(meta.url, { redirect: 'error',
                signal: AbortSignal.timeout(30000) });
              if (!bytes.ok) return { ok: false, errorCode: 'EXPORT_ATTACHMENT_FAILED' };
              attachment.data = Buffer.from(await bytes.arrayBuffer()).toString('base64');
              attachment.size = Buffer.from(attachment.data, 'base64').length;
            }
          }
        } catch {
          return { ok: false, errorCode: 'EXPORT_ATTACHMENT_FAILED' };
        }
        return { ok: true, package: pack, filename: 'cindy-web-task-' + String(input.taskId).split(':').at(-1) + '.json' };
      }
      // Import delegates to the journaled core; target authorization is checked here
      // and again by the core, including duplicate/adopt/race and post-plan paths.
      return withImportLock(async () => {
        const invalid = validateImportPackage(input.package);
        if (invalid) return { ok: false, errorCode: invalid };
        const targetGroupId = typeof input.targetGroupId === 'string' ? input.targetGroupId : '';
        if (!targetGroupId) return { ok: false, errorCode: 'TARGET_REQUIRED' };
        const listedNow = await groupAction('groups', [], s.pair.membership, request);
        if (!listedNow.ok) return listedNow;
        const target = (listedNow.groups || []).find((group) => group.id === targetGroupId);
        if (!target) return { ok: false, errorCode: 'TARGET_NOT_FOUND' };
        const bot = (target.members || []).find((member) => member.actorKind === 'bot'
          && member.status === 'active');
        if (!bot) return { ok: false, errorCode: 'TARGET_NO_BOT' };
        if ((target.plans || []).some((plan) => plan.status === 'running' || plan.status === 'waiting'))
          return { ok: false, errorCode: 'TARGET_BUSY' };
        const dbFile = process.env.CINDY_SELFHOST_DB;
        if (!dbFile) return { ok: false, errorCode: 'IMPORT_UNAVAILABLE' };
        try {
          return await runImport({
            databasePath: dbFile,
            accountId,
            actorName: s.pair.membership.name || s.pair.membership.email || 'Web user',
            package: input.package,
            target: { room: target.id, botId: bot.actorId, name: target.name },
            createPlan: (body) => request('/v1/conversations/' + encodeURIComponent(target.id) + '/plans',
              'POST', body),
            uploadAttachment: async (attachment) => {
              const bytes = Buffer.from(String(attachment.data || ''), 'base64');
              if (!bytes.length || bytes.length > 100 * 1024 * 1024) throw new Error('INVALID_ATTACHMENT');
              // Deterministic per source attachment id: a retry or concurrent import
              // reserves the same room/actor/op row instead of creating a second upload.
              const operationId = 'import-media:' + String(attachment.mediaId || randomUUID());
              const reserved = await request('/v1/conversations/' + encodeURIComponent(target.id) + '/media',
                'POST', { operationId, name: String(attachment.name || 'attachment').slice(0, 255),
                  type: String(attachment.mimeType || 'application/octet-stream').slice(0, 255),
                  size: bytes.length });
              if (!reserved || typeof reserved.uploadUrl !== 'string') throw new Error('ATTACHMENT_RESERVE_FAILED');
              const put = await fetchImpl(reserved.uploadUrl, { method: 'PUT',
                headers: { 'content-type': String(attachment.mimeType || 'application/octet-stream') },
                body: bytes, signal: AbortSignal.timeout(60000) });
              if (!put.ok) throw new Error('ATTACHMENT_UPLOAD_FAILED');
              await request('/v1/conversations/' + encodeURIComponent(target.id) + '/media/'
                + reserved.id + '/complete', 'POST', { operationId });
              return reserved.id;
            },
            // Link only after the import has a plan and still-authorized target. The
            // operation id is the media reservation op, so no other media can be linked.
            linkAttachment: async (mediaId) => {
              if (process.env.CINDY_HOST_IMPORT_FAIL_LINK === '1')
                throw new Error('injected link failure');
              // The link route verifies the reservation operation id. The Host owns this
              // database, so read the exact op instead of guessing from the new media id.
              if (!dbFile) throw new Error('IMPORT_UNAVAILABLE');
              const { DatabaseSync } = await import('node:sqlite');
              const media = new DatabaseSync(dbFile, { readOnly: true });
              let operationId;
              try {
                operationId = media.prepare('SELECT op FROM chat_media WHERE id=? AND room=?')
                  .get(mediaId, target.id)?.op;
              } finally { media.close(); }
              if (typeof operationId !== 'string') throw new Error('ATTACHMENT_OPERATION_MISSING');
              await request('/v1/conversations/' + encodeURIComponent(target.id) + '/media/'
                + mediaId + '/link', 'POST', { operationId });
            },
            // Synthetic race used by the import acceptance: the last link has just
            // returned, then the target bot membership disappears before final recheck.
            afterLink: async () => {
              if (process.env.CINDY_HOST_IMPORT_REVOKE_AFTER_LINK !== '1') return;
              await request('/v1/conversations/' + encodeURIComponent(target.id) + '/members',
                'POST', { operationId: 'import-race:' + randomUUID(),
                  actorId: bot.actorId, action: 'remove' });
            },
            env: process.env,
          });
        } catch (error) {
          console.error('taskImport failed', error);
          return { ok: false, errorCode: 'IMPORT_FAILED' };
        }
      });
    }
    if (action === 'projectInfoSnapshot' || action === 'projectInfoUpdate'
        || action === 'projectAliasList' || action === 'projectAliasSet' || action === 'projectAliasDelete'
        || action === 'projectAutoIcon' || action === 'projectIconImage' || action === 'taskTagsExecute') {
      const accountId = s.pair.membership.id;
      const input = args?.[0] || {};
      const profile = process.env.CINDY_SELFHOST_PROFILE_DIR;
      if (!profile) return { ok: false, errorCode: 'PROJECT_STORE_UNAVAILABLE' };
      if (action === 'taskTagsExecute') {
        try { return { ok: true, ...executeTaskTags(profile, accountId, input) }; }
        catch (error) { return { ok: false, errorCode: String(error?.message || 'TASK_TAG_FAILED') }; }
      }
      const store = projectStoreFor(accountId);
      const rooms = await roomsForProjectStore(request);
      ensureProjects(store, rooms);
      if (action === 'projectInfoSnapshot') {
        return { ok: true, ...projectInfoSnapshot(store, accountId, 1) };
      }
      if (action === 'projectAliasList') {
        return { ok: true, aliases: listProjectAliases(store) };
      }
      if (action === 'projectAliasSet') {
        try { return { ok: true, alias: setProjectAlias(store, input.projectKey, input.alias) }; }
        catch (error) { return { ok: false, errorCode: String(error?.message || 'PROJECT_ALIAS_FAILED') }; }
      }
      if (action === 'projectAliasDelete') {
        try { return { ok: true, ...deleteProjectAlias(store, input.projectKey) }; }
        catch (error) { return { ok: false, errorCode: String(error?.message || 'PROJECT_ALIAS_FAILED') }; }
      }
      if (action === 'projectAutoIcon') return { ok: true, result: null };
      if (action === 'projectIconImage') return { ok: true, result: null };
      if (action === 'projectInfoUpdate') {
        if (input.ownerStamp && input.ownerStamp.dataOwnerId !== accountId)
          return { ok: false, errorCode: 'ACCOUNT_CHANGED' };
        try {
          if (input.create) {
            const requested = input?.value?.directories?.[0]?.path;
            let directory = typeof requested === 'string' && path.isAbsolute(requested)
              ? requested : '';
            if (!directory) {
              const name = typeof input?.value?.name === 'string' && input.value.name.trim()
                ? input.value.name.trim() : 'project';
              directory = path.join(selfhostProjectRoot(profile),
                name.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, '-').replace(/^-+|-+$/g, '').slice(0, 40)
                + '-' + randomUUID().slice(0, 8));
            }
            fs.mkdirSync(directory, { recursive: true, mode: 0o700 });
            const actors = await request('/v1/actors');
            const bot = Array.isArray(actors) ? actors.find((actor) => actor.kind === 'bot') : null;
            if (!bot) return { ok: false, errorCode: 'PROJECT_NO_BOT' };
            const roomName = typeof input?.value?.name === 'string' && input.value.name.trim()
              ? input.value.name.trim() : path.basename(directory);
            const room = await request('/v1/conversations', 'POST', {
              kind: 'group', operationId: 'web-project:' + randomUUID(),
              name: roomName.slice(0, 100), participants: [bot.id],
            });
            const project = createProjectRecord(store, room.id, roomName, directory, input.value || {});
            return { ok: true, ...projectInfoSnapshot(store, accountId, 1),
              createdProjectKey: project.projectKey, createdRoomId: room.id };
          }
          return { ok: true, ...updateProjectInfo(store, input, accountId) };
        } catch (error) {
          return { ok: false, errorCode: String(error?.message || 'PROJECT_UPDATE_FAILED') };
        }
      }
    }
    if (action === 'worktreeList' || action === 'worktreeDetail' || action === 'worktreeReview') {
      const cli = process.env.CINDY_SELFHOST_WORKTREE_CLI;
      const python = process.env.CINDY_SELFHOST_PYTHON;
      const database = process.env.CINDY_SELFHOST_DB;
      const profile = process.env.CINDY_SELFHOST_PROFILE_DIR;
      if (!cli || !python || !database || !profile)
        return { ok: false, errorCode: 'WORKTREE_UNAVAILABLE',
          detail: 'operator worktree CLI/python/database/profile paths are not configured' };
      const listed = await groupAction('groups', [], s.pair.membership, request);
      if (!listed.ok) return listed;
      const roomIds = (listed.groups || []).map((group) => group.id);
      cleanupStaleTokens(profile);
      const pauseMs = Number(process.env.CINDY_WORKTREE_TEST_PAUSE_MS || 0);
      const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
      const stillAllowed = async (room) => {
        const again = await groupAction('groups', [], s.pair.membership, request);
        return again.ok && (again.groups || []).some((group) => group.id === room);
      };
      if (action === 'worktreeList') {
        return { ok: true, items: listDeliveries(database, roomIds) };
      }
      const input = args?.[0] || {};
      if (typeof input.delivery !== 'string' || !/^[0-9a-f-]{36}$/i.test(input.delivery))
        return { ok: false, errorCode: 'INVALID_PARAMS' };
      const info = deliveryRoom(database, input.delivery);
      if (!info || !roomIds.includes(info.room)) return { ok: false, errorCode: 'NOT_FOUND' };
      if (action === 'worktreeDetail') {
        try {
          const detail = await deliveryDetail({ python, cli, db: database,
            delivery: input.delivery });
          if (pauseMs > 0) await sleep(pauseMs);
          // Revalidate after the asynchronous read: a revoked membership must not leak
          // the delivery diff or metadata.
          if (!(await stillAllowed(info.room))) return { ok: false, errorCode: 'NOT_FOUND' };
          return { ok: true, delivery: detail };
        } catch (error) {
          return { ok: false, errorCode: error.code || 'WORKTREE_UNAVAILABLE' };
        }
      }
      if (info.state !== 'open') return { ok: false, errorCode: 'DELIVERY_CLOSED' };
      if (pauseMs > 0) await sleep(pauseMs);
      if (!(await stillAllowed(info.room))) return { ok: false, errorCode: 'NOT_FOUND' };
      const result = await submitReview({ python, cli, db: database, profile,
        accessToken: s.pair.accessToken, delivery: input.delivery,
        decision: input.decision, note: input.note, expectCommit: input.expectCommit });
      if (pauseMs > 0) await sleep(pauseMs);
      if (!(await stillAllowed(info.room))) return { ok: false, errorCode: 'NOT_FOUND' };
      if (result?.ok === false) return result;
      return { ok: true, review: result };
    }
    if (action === 'taskInboxList' || action === 'taskInboxPatch') {
      const accountId = s.pair.membership.id;
      const input = args?.[0] || {};
      const matchesAccount = () => s.pair?.membership.id === accountId && input.accountId === accountId;
      if (!matchesAccount()) return { ok: false, errorCode: 'ACCOUNT_CHANGED' };
      const approvedModel = process.env.CINDY_SELFHOST_APPROVED_MODEL || '';
      if (action === 'taskInboxList') {
        const listed = await groupAction('groups', [], s.pair.membership, request);
        if (!matchesAccount()) return { ok: false, errorCode: 'ACCOUNT_CHANGED' };
        if (!listed.ok) return listed;
        const state = readInboxState();
        const account = accountState(state, accountId);
        const projectStore = projectStoreFor(accountId);
        const projects = ensureProjects(projectStore, listed.groups || []);
        return { ok: true, tasks: buildTasks({ groups: listed.groups || [], accountId, projects,
                                              approvedModel, state: account }) };
      }
      const parsed = parseTaskId(input.taskId);
      const invalid = validatePatch(input.patch);
      if (!parsed || typeof input.operationId !== 'string' || !/^[a-z0-9-]{1,128}$/i.test(input.operationId) || invalid) return { ok: false, errorCode: invalid || 'INVALID_PARAMS' };
      return withInboxLock(async () => {
        const state = readInboxState();
        const account = accountState(state, accountId);
        if (!matchesAccount()) return { ok: false, errorCode: 'ACCOUNT_CHANGED' };
        const listed = await groupAction('groups', [], s.pair.membership, request);
        if (!matchesAccount()) return { ok: false, errorCode: 'ACCOUNT_CHANGED' };
        if (!listed.ok) return listed;
        const projectStore = projectStoreFor(accountId);
        const projects = ensureProjects(projectStore, listed.groups || []);
        const before = buildTasks({ groups: listed.groups || [], accountId, projects, approvedModel,
                                    state: account });
        const task = before.find((row) => row.id === input.taskId) || null;
        if (!task) return { ok: false, errorCode: 'NOT_FOUND' };
        const operation = rememberOperation(account, input.operationId, input.taskId, input.patch);
        if (operation === 'conflict') return { ok: false, errorCode: 'OPERATION_CONFLICT' };
        const duplicate = operation === 'duplicate';
        const stale = staleReplay(task, input.patch, input.replayFrom);
        if (!duplicate) {
          if (!stale) account.tasks[input.taskId] = applyPatch({
            task, meta: account.tasks[input.taskId], patch: input.patch, now: Date.now(),
          });
          writeInboxState(state);
        }
        const after = buildTasks({ groups: listed.groups || [], accountId, projects, approvedModel,
                                   state: account });
        const current = after.find((row) => row.id === input.taskId)
          || { ...task, ...(account.tasks[input.taskId] || {}) };
        return { ok: true, task: current, duplicate };
      });
    }
    if (action === 'partnerExecution') {
      // Read-only projection of the operator's associations. The page can never grant:
      // link-partner is the explicit local operator step. Grant state comes from the
      // selfhost DB read-only; process identity from /proc. No token or endpoint is exposed.
      const actors = await request('/v1/actors');
      const ownedBots = (Array.isArray(actors) ? actors : []).filter((actor) => actor.kind === 'bot');
      const readSmallJson = (pathValue) => {
        if (typeof pathValue !== 'string' || !pathValue) return null;
        try {
          const text = fs.readFileSync(pathValue, 'utf8');
          if (text.length > 256 * 1024) return null;
          return JSON.parse(text);
        } catch { return null; }
      };
      const links = readSmallJson(process.env.CINDY_SELFHOST_PARTNER_LINKS);
      const statuses = readSmallJson(process.env.CINDY_SELFHOST_RUNNER_STATUS);
      const db = await selfhostGrantDb();
      const queryGrant = (grantId) => {
        if (!db) throw new Error('grant-db-unavailable');
        const row = db.prepare(GRANT_QUERY_SQL).get(grantId);
        if (!row) return null;
        return {
          grantId: row.grantId,
          projectId: row.projectId,
          botId: row.botId,
          active: Boolean(row.active),
          expiresAt: row.expiresAt,
          ownerAccountId: row.ownerAccountId,
          actorKind: row.actorKind,
          approved: Boolean(row.approved),
        };
      };
      return computePartnerExecutions({
        actors: ownedBots,
        links,
        statuses,
        accountId: s.pair.membership.id,
        expectedProjectId: process.env.CINDY_SELFHOST_PROJECT_ID,
        approvedModel: process.env.CINDY_SELFHOST_APPROVED_MODEL,
        profile: process.env.CINDY_SELFHOST_PROFILE_DIR || '<profile>',
        queryGrant,
      });
    }
    async function request(path, method = 'GET', body) {
      if (!path.startsWith('/v1/')) throw new Error('INVALID_PATH');
      const options = {
        method,
        headers: {
          'content-type': 'application/json',
          authorization: 'Bearer ' + s.pair.accessToken,
        },
        ...(body ? { body: JSON.stringify(body) } : {}),
        redirect: 'error',
        signal: AbortSignal.timeout(12000),
      };
      let res = await fetchImpl(new URL(path, base), options);
      if (res.status === 401) {
        try {
          s.pair = await s.client.refresh(s.pair.refreshToken);
        } catch (error) {
          if (error?.statusCode === 401) {
            clearAccount(s);
          }
          throw error;
        }
        options.headers.authorization = 'Bearer ' + s.pair.accessToken;
        res = await fetchImpl(new URL(path, base), options);
      }
      if (!res.ok) {
        // The Chat Server answers `{error:{code,details?}}`; keep the stable code so the
        // renderer's ChatServerResult failure path can localize it instead of a generic error.
        const body = await res.json().catch(() => null);
        const error = Object.assign(new Error('Chat action failed'), {
          status: res.status,
          code: typeof body?.error?.code === 'string' ? body.error.code : null,
        });
        if (body?.error?.details !== undefined) error.details = body.error.details;
        throw error;
      }
      return res.json();
    }
    return groupAction(action, args, s.pair.membership, request);
  }
  return {
    run(caller, action, args) {
      const s = record(caller);
      const job = s.tail.then(() => call(s, action, args));
      s.tail = job.catch(() => {});
      return job;
    },
    watch(caller, room, after, notify, finish) {
      const s = sessions.get(caller);
      if (
        !s?.pair ||
        s.watches.size >= 4 ||
        !/^[0-9a-f-]{36}$/i.test(room) ||
        !/^[0-9]{1,19}$/.test(after)
      )
        return null;
      const address = new URL('/v1/ws', base);
      address.protocol = 'wss:';
      const ws = new WebSocket(address, {
        followRedirects: false,
        handshakeTimeout: 8000,
        maxPayload: 1024 * 1024,
      });
      const scope = 'conversation:' + room;
      const close = () => {
        s.watches.delete(close);
        ws.terminate();
      };
      s.watches.add(close);
      ws.on('open', () =>
        ws.send(JSON.stringify({ type: 'auth', token: s.pair?.accessToken })),
      );
      ws.on('message', (packet) => {
        try {
          const msg = JSON.parse(packet.toString());
          if (msg.type === 'ready' && msg.actorId === s.pair?.membership.id)
            ws.send(JSON.stringify({ type: 'subscribe', scope, after }));
          else if (
            msg.type === 'changes' &&
            msg.scope === scope &&
            /^[0-9]{1,19}$/.test(msg.cursor)
          ) {
            notify(msg.cursor);
            ws.send(JSON.stringify({ type: 'ack', scope, cursor: msg.cursor }));
          }
        } catch {
          close();
        }
      });
      ws.on('error', () => {});
      ws.on('close', () => {
        s.watches.delete(close);
        finish();
      });
      return close;
    },
    /** Same-origin media bytes for the signed-in caller; the Chat Server re-checks
     * the caller's current membership on every metadata and byte request. */
    async mediaRead(caller, room, mediaId, range) {
      const s = sessions.get(caller);
      if (!s?.pair) throw Object.assign(new Error('Sign in required'), { status: 401 });
      if (!/^[0-9a-f-]{36}$/i.test(room) || !/^[0-9a-f-]{36}$/i.test(mediaId))
        throw Object.assign(new Error('Invalid media address'), { status: 400 });
      const metadata = async () => {
        let res = await fetchImpl(new URL('/v1/conversations/' + room + '/media/' + mediaId, base), {
          headers: { authorization: 'Bearer ' + s.pair.accessToken },
          redirect: 'error', signal: AbortSignal.timeout(12000),
        });
        if (res.status === 401) {
          try { s.pair = await s.client.refresh(s.pair.refreshToken); }
          catch (error) {
            if (error?.statusCode === 401) clearAccount(s);
            throw error;
          }
          res = await fetchImpl(new URL('/v1/conversations/' + room + '/media/' + mediaId, base), {
            headers: { authorization: 'Bearer ' + s.pair.accessToken },
            redirect: 'error', signal: AbortSignal.timeout(12000),
          });
        }
        if (!res.ok) {
          const body = await res.json().catch(() => null);
          throw Object.assign(new Error('media metadata failed'), {
            status: res.status,
            code: typeof body?.error?.code === 'string' ? body.error.code : null,
          });
        }
        return res.json();
      };
      const meta = await metadata();
      if (!meta || typeof meta.url !== 'string')
        throw Object.assign(new Error('Invalid media metadata'), { status: 502 });
      const bytes = await fetchImpl(meta.url, {
        headers: range ? { range } : {}, redirect: 'error',
        signal: AbortSignal.timeout(30000),
      });
      if (!bytes.ok && bytes.status !== 206)
        throw Object.assign(new Error('media bytes failed'), { status: bytes.status || 502 });
      // Never forward the uploader's declared type to the browser. The Chat Server
      // download route already turns every non-image into an octet-stream attachment;
      // enforce the same allowlist here so a proxy or misconfigured store cannot make
      // HTML/SVG active on the Host origin.
      const safeImage = /^(image\/(png|jpeg|gif|webp|avif))(;|$)/i
        .test(bytes.headers.get('content-type') || '');
      const contentType = safeImage
        ? bytes.headers.get('content-type').split(';', 1)[0].trim().toLowerCase()
        : 'application/octet-stream';
      return {
        status: bytes.status,
        body: bytes.body,
        headers: {
          'content-type': contentType,
          'content-length': bytes.headers.get('content-length') || '',
          'content-range': bytes.headers.get('content-range') || '',
          'accept-ranges': 'bytes',
          'content-disposition': safeImage ? 'inline' : 'attachment',
          'content-security-policy': "sandbox; default-src 'none'",
          'referrer-policy': 'no-referrer',
          'cache-control': 'private, no-store',
          'x-content-type-options': 'nosniff',
        },
        name: typeof meta.name === 'string' ? meta.name : 'attachment',
      };
    },
    forget(caller) {
      const session = sessions.get(caller);
      sessions.delete(caller);
      if (session) for (const close of session.watches) close();
      if (session)
        void session.tail
          .then(() => call(session, 'logout', []))
          .catch(() => {});
    },
  };
}
