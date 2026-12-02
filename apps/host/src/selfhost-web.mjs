import WebSocket from 'ws';
import { randomUUID } from 'node:crypto';
import { CindyAuthClient } from '@cindy/auth-client';
import { mapMembershipToAuthUser } from '../../desktop/src/shared/authUser.ts';
import fs from 'node:fs';
import { groupAction } from './selfhost-web-groups.mjs';
import { readSelfhostBotCatalog } from './selfhost-web-catalog.mjs';
import { computePartnerExecutions, GRANT_QUERY_SQL } from './selfhost-web-partner-status.mjs';
import { accountState, applyPatch, buildTasks, parseTaskId, rememberOperation, staleReplay, validatePatch } from './selfhost-web-inbox.mjs';
import { buildExportPackage, buildSearchResponse, validateImportPackage } from './selfhost-web-history.mjs';

let inboxTail = Promise.resolve();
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
    if (action === 'modelCatalog') return readSelfhostBotCatalog();
    if (action === 'taskSearch' || action === 'taskExport' || action === 'taskImport') {
      const input = args?.[0] || {};
      const accountId = s.pair.membership.id;
      const listed = await groupAction('groups', [], s.pair.membership, request);
      if (!listed.ok) return listed;
      const groups = listed.groups || [];
      const state = readInboxState();
      const account = accountState(state, accountId);
      const rows = buildTasks({ groups, accountId,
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
        return { ok: true, package: pack, filename: 'cindy-web-task-' + String(input.taskId).split(':').at(-1) + '.json' };
      }
      // Import: validate the portable Web package, then create a real plan in one of the
      // account's groups that already has a bot. The source and transcript are inserted
      // directly so importing never wakes a bot turn; the plan itself uses the normal route.
      const invalid = validateImportPackage(input.package);
      if (invalid) return { ok: false, errorCode: invalid };
      const pack = input.package;
      const botGroups = groups.map((group) => ({ group,
          bot: (group.members || []).find((member) => member.actorKind === 'bot' && member.status === 'active') }))
        .filter((item) => item.bot);
      // A group with a running/waiting arrangement cannot accept another plan. Prefer a
      // matching room that can, otherwise a fresh imported-task group with the same bot.
      const eligible = botGroups.filter((item) => !(item.group.plans || [])
        .some((plan) => plan.status === 'running' || plan.status === 'waiting'));
      let target = eligible.find((item) => item.group.name === pack.roomName) || eligible[0];
      if (!target) {
        const bot = botGroups[0]?.bot;
        if (!bot) return { ok: false, errorCode: 'NO_IMPORT_TARGET' };
        try {
          const created = await request('/v1/conversations', 'POST', {
            kind: 'group', operationId: crypto.randomUUID(),
            name: ('Imported: ' + pack.title).slice(0, 100), participants: [bot.actorId],
          });
          target = { group: { id: created.id, name: ('Imported: ' + pack.title).slice(0, 100) }, bot };
        } catch {
          return { ok: false, errorCode: 'IMPORT_TARGET_UNAVAILABLE' };
        }
      }
      const dbFile = process.env.CINDY_SELFHOST_DB;
      if (!dbFile) return { ok: false, errorCode: 'IMPORT_UNAVAILABLE' };
      let DatabaseSync;
      try { ({ DatabaseSync } = await import('node:sqlite')); }
      catch { return { ok: false, errorCode: 'IMPORT_UNAVAILABLE' }; }
      const room = target.group.id;
      const botId = target.bot.actorId;
      const actorId = accountId;
      const actorName = s.pair.membership.name || s.pair.membership.email || 'Web user';
      const inserted = [];
      try {
        const database = new DatabaseSync(dbFile, { readOnly: false });
        database.exec('PRAGMA busy_timeout=5000');
        try {
          const maxSeq = database.prepare('SELECT COALESCE(MAX(seq),0) AS s FROM messages WHERE room=?').get(room).s;
          const insert = database.prepare('INSERT INTO messages(room,id,seq,root,body) VALUES(?,?,?,NULL,?)');
          const at = new Date().toISOString();
          const sourceId = crypto.randomUUID();
          const first = pack.messages.find((message) => message.authorKind === 'user') || pack.messages[0];
          const sourceText = first?.text || pack.request;
          const body = (id, seq, kind, name, text) => JSON.stringify({
            author: { kind: kind === 'assistant' ? 'bot' : (kind === 'system' ? 'system' : 'human'), name },
            authorId: kind === 'assistant' ? botId : (kind === 'system' ? botId : actorId),
            content: [{ type: 'text', text }], createdAt: at, deleted: false, id,
            mentions: [], reactions: [], replyCount: 0, revision: 1, seq: String(seq), threadRootId: null,
          });
          insert.run(room, sourceId, maxSeq + 1, body(sourceId, maxSeq + 1, 'user', actorName, sourceText));
          inserted.push(sourceId);
          let seq = maxSeq + 1;
          for (const message of pack.messages) {
            const id = crypto.randomUUID();
            seq += 1;
            insert.run(room, id, seq, body(id, seq, message.authorKind, message.authorName || actorName, message.text));
            inserted.push(id);
          }
          const plan = await request('/v1/conversations/' + encodeURIComponent(room) + '/plans', 'POST', {
            operationId: crypto.randomUUID(),
            sourceMessageId: sourceId,
            organizerId: botId,
            request: pack.request,
            steps: (pack.steps.length ? pack.steps : [{ task: pack.request }])
              .slice(0, 12).map((step) => ({ botId, task: step.task })),
          });
          return { ok: true, taskId: 'web-plan:' + room + ':' + plan.id, roomId: room,
                   roomName: target.group.name, title: pack.title };
        } finally { database.close(); }
      } catch (error) {
        return { ok: false, errorCode: 'IMPORT_FAILED' };
      }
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
        return { ok: true, tasks: buildTasks({ groups: listed.groups || [], accountId,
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
        const before = buildTasks({ groups: listed.groups || [], accountId, approvedModel,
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
        const after = buildTasks({ groups: listed.groups || [], accountId, approvedModel,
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
