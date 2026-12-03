/**
 * Journaled Web task import.
 *
 * The journal lives in the same SQLite database as messages and plans, so Host
 * restarts and concurrent Host processes share one reservation and one canonical
 * content hash. Messages + reservation commit together; plan creation follows the
 * documented HTTP route, with plan-by-source adoption for a lost response and
 * compensation that deletes only this operation's messages when no plan references
 * the source. A cleanup failure leaves a cleanup_needed journal row for recovery.
 */
import { createHash } from 'node:crypto';
import { canonicalImportPackage, validateImportPackage } from './selfhost-web-history.mjs';

export function ensureImportSchema(database) {
  const columns = database.prepare('PRAGMA table_info(web_task_imports)').all().map((row) => row.name);
  const create = `CREATE TABLE IF NOT EXISTS web_task_imports (
    op_id TEXT NOT NULL, account TEXT NOT NULL, target_room TEXT NOT NULL,
    content_hash TEXT NOT NULL, state TEXT NOT NULL, source_id TEXT,
    message_ids TEXT NOT NULL DEFAULT '[]', plan_id TEXT, created TEXT NOT NULL,
    updated TEXT NOT NULL, error TEXT, lease_until INTEGER NOT NULL DEFAULT 0,
    owner TEXT, PRIMARY KEY(account, op_id), UNIQUE(account, target_room, content_hash))`;
  const indexes = columns.length
    ? database.prepare('PRAGMA index_list(web_task_imports)').all() : [];
  const hasTriple = indexes.some((index) => Number(index.unique) === 1
    && database.prepare(`PRAGMA index_info('${String(index.name).replace(/'/g, "''")}')`)
      .all().map((column) => column.name).join(',') === 'account,target_room,content_hash');
  const hasLease = columns.includes('lease_until') && columns.includes('owner');
  if (columns.length && (!hasLease || !hasTriple)) {
    database.exec('BEGIN IMMEDIATE');
    try {
      database.exec(create.replace('web_task_imports (', 'web_task_imports_new ('));
      const leaseColumns = hasLease ? 'lease_until,owner' : '0,NULL';
      database.exec(`INSERT OR IGNORE INTO web_task_imports_new
        (op_id,account,target_room,content_hash,state,source_id,message_ids,plan_id,created,updated,error,lease_until,owner)
        SELECT op_id,account,target_room,content_hash,state,source_id,message_ids,plan_id,created,updated,error,${leaseColumns}
        FROM web_task_imports`);
      database.exec('DROP TABLE web_task_imports');
      database.exec('ALTER TABLE web_task_imports_new RENAME TO web_task_imports');
      database.exec('COMMIT');
    } catch (error) {
      database.exec('ROLLBACK');
      throw error;
    }
    return;
  }
  database.exec(create);
}

export function importPlanForSource(database, room, sourceId) {
  if (!sourceId) return null;
  return database.prepare('SELECT id,status FROM group_plans WHERE room=? AND source=?').get(room, sourceId);
}

export function deleteImportMessages(database, room, ids) {
  const remove = database.prepare('DELETE FROM messages WHERE room=? AND id=?');
  for (const id of Array.isArray(ids) ? ids : []) remove.run(room, id);
}

/**
 * @param {object} input
 * @param {string} input.databasePath
 * @param {string} input.accountId
 * @param {string} input.actorName
 * @param {object} input.package validated by validateImportPackage
 * @param {{room:string,botId:string,name:string}} input.target
 * @param {(body:object)=>Promise<object>} input.createPlan sends the documented plan POST
 * @param {(attachment:object,messageIndex:number,attachmentIndex:number)=>Promise<string>} [input.uploadAttachment]
 * @param {NodeJS.ProcessEnv} [input.env]
 */
export async function runImport({ databasePath, accountId, actorName, package: value,
  target, createPlan, uploadAttachment, linkAttachment, afterLink, beforeCompensation,
  env = process.env }) {
  const invalid = validateImportPackage(value);
  if (invalid) return { ok: false, errorCode: invalid };
  const canonical = canonicalImportPackage(value);
  const pack = JSON.parse(canonical);
  const hash = createHash('sha256').update(canonical).digest('hex');
  const room = target.room;
  const operationId = 'imp-' + createHash('sha256')
    .update(accountId + '\0' + room + '\0' + hash).digest('hex');
  const botId = target.botId;
  let DatabaseSync;
  try { ({ DatabaseSync } = await import('node:sqlite')); }
  catch { return { ok: false, errorCode: 'IMPORT_UNAVAILABLE' }; }
  const database = new DatabaseSync(databasePath, { readOnly: false });
  database.exec('PRAGMA busy_timeout=5000');
  const nowIso = () => new Date().toISOString();
  const taskIdFor = (roomId, planId) => 'web-plan:' + roomId + ':' + planId;
  const leaseMs = Number(env.CINDY_HOST_IMPORT_LEASE_MS || 120000);
  const owner = crypto.randomUUID();
  const lease = () => Date.now() + leaseMs;
  /** Link only media referenced by already committed import messages. The callback is
   * idempotent on the media route; a failure leaves the media unlinked for a retry. */
  const linkMessageMedia = async (messageIds) => {
    let ids = [];
    try { ids = JSON.parse(messageIds || '[]'); } catch { return false; }
    if (!Array.isArray(ids) || ids.length === 0) return true;
    const placeholders = ids.map(() => '?').join(',');
    const rows = database.prepare(`SELECT body FROM messages WHERE room=? AND id IN (${placeholders})`)
      .all(room, ...ids);
    const mediaIds = new Set();
    for (const row of rows) {
      let body;
      try { body = JSON.parse(row.body); } catch { continue; }
      for (const block of Array.isArray(body?.content) ? body.content : []) {
        if (block?.type === 'media' && typeof block.mediaId === 'string') mediaIds.add(block.mediaId);
      }
    }
    if (mediaIds.size === 0) return true;
    if (typeof linkAttachment !== 'function') return false;
    for (const mediaId of mediaIds) {
      try { await linkAttachment(mediaId); }
      catch { return false; }
    }
    return true;
  };
  const linkMedia = async (ids) => {
    if (!ids.length) return true;
    if (typeof linkAttachment !== 'function') return false;
    for (const mediaId of ids) {
      try { await linkAttachment(mediaId); }
      catch { return false; }
    }
    return true;
  };
  const targetAuthorized = () => {
    const memberOf = database.prepare('SELECT 1 FROM members WHERE room=? AND actor=?');
    if (!memberOf.get(room, accountId) || !memberOf.get(room, botId)) return false;
    const projectRow = database.prepare('SELECT project FROM control_rooms WHERE room=?').get(room);
    if (projectRow && !database.prepare('SELECT 1 FROM control_bots WHERE project=? AND bot=?')
      .get(projectRow.project, botId)) return false;
    return true;
  };
  try {
    ensureImportSchema(database);
    const staleMs = Number(env.CINDY_HOST_IMPORT_STALE_MS || 15000);
    // Recover stale journals for this account before reserving new content. A plan
    // by source means the operation committed; otherwise its own messages are removed
    // only when no plan references the source.
    database.exec('BEGIN IMMEDIATE');
    try {
      const staleRows = database.prepare(`SELECT * FROM web_task_imports
        WHERE account=? AND state IN ('reserved','messages_committed','cleanup_needed')`).all(accountId);
      for (const row of staleRows) {
        const plan = importPlanForSource(database, row.target_room, row.source_id);
        if (plan) {
          database.prepare("UPDATE web_task_imports SET state='done', plan_id=?, error=NULL, lease_until=0, updated=? WHERE account=? AND op_id=?")
            .run(plan.id, nowIso(), row.account, row.op_id);
          continue;
        }
        const leaseUntil = Number(row.lease_until || 0);
        if (leaseUntil > Date.now()) continue; // the first request is still active
        const age = Date.now() - Date.parse(row.updated || row.created || 0);
        if (leaseUntil === 0 && age < staleMs) continue;
        let ids = [];
        try { ids = JSON.parse(row.message_ids || '[]'); } catch { ids = []; }
        deleteImportMessages(database, row.target_room, ids);
        database.prepare('DELETE FROM web_task_imports WHERE account=? AND op_id=?').run(row.account, row.op_id);
      }
      database.exec('COMMIT');
    } catch (error) {
      database.exec('ROLLBACK');
      throw error;
    }
    const existing = database.prepare('SELECT * FROM web_task_imports WHERE account=? AND target_room=? AND content_hash=?')
      .get(accountId, room, hash);
    if (existing) {
      const plan = existing.source_id
        ? importPlanForSource(database, room, existing.source_id) : null;
      if (plan) {
        if (!targetAuthorized()) return { ok: false, errorCode: 'TARGET_REVOKED' };
        if (!(await linkMessageMedia(existing.message_ids)))
          return { ok: false, errorCode: 'IMPORT_LINK_FAILED', operationId: existing.op_id };
        if (typeof afterLink === 'function') await afterLink();
        if (!targetAuthorized()) return { ok: false, errorCode: 'TARGET_REVOKED' };
        if (existing.state !== 'done') {
          const adopt = database.prepare("UPDATE web_task_imports SET state='done', plan_id=?, error=NULL, lease_until=0, updated=? WHERE account=? AND op_id=? AND owner=?")
            .run(plan.id, nowIso(), accountId, existing.op_id, existing.owner);
          if (adopt.changes === 0) return { ok: false, errorCode: 'IMPORT_FENCED', operationId: existing.op_id };
        }
        return { ok: true, taskId: taskIdFor(room, plan.id), duplicate: true,
                 operationId: existing.op_id };
      }
      if (existing.state === 'done') {
        // The plan no longer exists: this journal row is stale. Remove it and its own
        // messages, then import fresh into the explicitly requested room.
        database.exec('BEGIN IMMEDIATE');
        try {
          let ids = [];
          try { ids = JSON.parse(existing.message_ids || '[]'); } catch { ids = []; }
          if (!importPlanForSource(database, room, existing.source_id)) {
            deleteImportMessages(database, room, ids);
            database.prepare('DELETE FROM web_task_imports WHERE account=? AND op_id=?').run(accountId, existing.op_id);
          }
          database.exec('COMMIT');
        } catch (error) {
          database.exec('ROLLBACK');
          throw error;
        }
      } else {
        return { ok: false, errorCode: 'IMPORT_IN_PROGRESS', operationId: existing.op_id };
      }
    }
    const inserted = [];
    let sourceId = null;
    // Upload before the write transaction: the Chat Server media routes write the same
    // SQLite database, so a reservation inside this transaction would deadlock.
    const preuploaded = [];
    for (const [messageIndex, message] of pack.messages.entries()) {
      const media = [];
      const attachments = Array.isArray(message.attachments) ? message.attachments : [];
      for (const [attachmentIndex, attachment] of attachments.entries()) {
        if (typeof uploadAttachment !== 'function')
          return { ok: false, errorCode: 'IMPORT_ATTACHMENTS_UNSUPPORTED' };
        const mediaId = await uploadAttachment(attachment, messageIndex, attachmentIndex);
        if (typeof mediaId !== 'string') return { ok: false, errorCode: 'IMPORT_ATTACHMENT_FAILED' };
        media.push({ type: 'media', mediaId });
      }
      preuploaded.push(media);
    }
    database.exec('BEGIN IMMEDIATE');
    try {
      const raced = database.prepare('SELECT * FROM web_task_imports WHERE account=? AND target_room=? AND content_hash=?')
        .get(accountId, room, hash);
      if (raced) {
        database.exec('ROLLBACK');
        const plan = raced.source_id ? importPlanForSource(database, room, raced.source_id) : null;
        if (plan) {
          if (!targetAuthorized()) return { ok: false, errorCode: 'TARGET_REVOKED' };
          return { ok: true, taskId: taskIdFor(room, plan.id), duplicate: true,
                   operationId: raced.op_id };
        }
        return { ok: false, errorCode: 'IMPORT_IN_PROGRESS', operationId: raced.op_id };
      }
      const memberOf = database.prepare('SELECT 1 FROM members WHERE room=? AND actor=?');
      if (!memberOf.get(room, accountId) || !memberOf.get(room, botId)) {
        throw Object.assign(new Error('TARGET_REVOKED'), { code: 'TARGET_REVOKED' });
      }
      const projectRow = database.prepare('SELECT project FROM control_rooms WHERE room=?').get(room);
      if (projectRow && !database.prepare('SELECT 1 FROM control_bots WHERE project=? AND bot=?')
        .get(projectRow.project, botId)) {
        throw Object.assign(new Error('TARGET_REVOKED'), { code: 'TARGET_REVOKED' });
      }
      const maxSeq = database.prepare('SELECT COALESCE(MAX(seq),0) AS s FROM messages WHERE room=?').get(room).s;
      const insert = database.prepare('INSERT INTO messages(room,id,seq,root,body) VALUES(?,?,?,NULL,?)');
      const body = (id, seq, kind, name, text, extra = {}, media = []) => JSON.stringify({
        author: { kind, name }, authorId: accountId,
        content: [...(text ? [{ type: 'text', text }] : []), ...media],
        createdAt: nowIso(), deleted: false, id,
        mentions: [], reactions: [], replyCount: 0, revision: 1, seq: String(seq),
        threadRootId: null, imported: true, ...extra,
      });
      sourceId = crypto.randomUUID();
      insert.run(room, sourceId, maxSeq + 1,
        body(sourceId, maxSeq + 1, 'human', actorName, '[导入任务] ' + pack.request,
          { importedPackage: hash, importedSource: true }));
      inserted.push(sourceId);
      let seq = maxSeq + 1;
      for (const [messageIndex, message] of pack.messages.entries()) {
        const media = preuploaded[messageIndex] || [];
        const id = crypto.randomUUID();
        seq += 1;
        const label = '[导入的历史 · 原作者: ' + String(message.authorName || '未知')
          + ' · ' + String(message.authorKind) + '] ';
        insert.run(room, id, seq, body(id, seq, 'system', 'Imported history',
          label + message.text, { importedAuthorName: message.authorName,
            importedAuthorKind: message.authorKind }, media));
        inserted.push(id);
      }
      database.prepare(`INSERT INTO web_task_imports
        (op_id,account,target_room,content_hash,state,source_id,message_ids,plan_id,created,updated,error,lease_until,owner)
        VALUES(?,?,?,?,'messages_committed',?,?,NULL,?,?,NULL,?,?)`)
        .run(operationId, accountId, room, hash, sourceId, JSON.stringify(inserted),
          nowIso(), nowIso(), lease(), owner);
      database.exec('COMMIT');
    } catch (error) {
      try { database.exec('ROLLBACK'); } catch {}
      if (error?.code === 'TARGET_REVOKED') return { ok: false, errorCode: 'TARGET_REVOKED' };
      const raced = database.prepare('SELECT * FROM web_task_imports WHERE account=? AND target_room=? AND content_hash=?')
        .get(accountId, room, hash);
      if (raced) {
        const plan = raced.source_id ? importPlanForSource(database, room, raced.source_id) : null;
        if (plan) {
          if (!targetAuthorized()) return { ok: false, errorCode: 'TARGET_REVOKED' };
          if (!(await linkMessageMedia(raced.message_ids)))
            return { ok: false, errorCode: 'IMPORT_LINK_FAILED', operationId: raced.op_id };
          if (typeof afterLink === 'function') await afterLink();
          if (!targetAuthorized()) return { ok: false, errorCode: 'TARGET_REVOKED' };
          return { ok: true, taskId: taskIdFor(room, plan.id), duplicate: true,
                   operationId: raced.op_id };
        }
        return { ok: false, errorCode: 'IMPORT_IN_PROGRESS', operationId: raced.op_id };
      }
      return { ok: false, errorCode: 'IMPORT_FAILED', operationId };
    }
    const extend = database.prepare('UPDATE web_task_imports SET lease_until=?, updated=? WHERE account=? AND op_id=? AND owner=?')
      .run(lease(), nowIso(), accountId, operationId, owner);
    if (extend.changes === 0) return { ok: false, errorCode: 'IMPORT_FENCED', operationId };
    const pauseMs = Number(env.CINDY_HOST_IMPORT_PAUSE_MS || 0);
    if (pauseMs > 0) await new Promise((resolve) => setTimeout(resolve, pauseMs));
    // Fencing: never create a plan for a reservation another process has recovered.
    const fence = database.prepare('UPDATE web_task_imports SET lease_until=?, updated=? WHERE account=? AND op_id=? AND owner=?')
      .run(lease(), nowIso(), accountId, operationId, owner);
    if (fence.changes === 0) return { ok: false, errorCode: 'IMPORT_FENCED', operationId };
    let plan = importPlanForSource(database, room, sourceId);
    if (!plan) {
      try {
        if (env.CINDY_HOST_IMPORT_FAIL_PLAN === '1') throw new Error('injected plan failure');
        plan = await createPlan({
          operationId, sourceMessageId: sourceId, organizerId: botId, request: pack.request,
          steps: (pack.steps.length ? pack.steps : [{ task: pack.request }])
            .slice(0, 12).map((step) => ({ botId, task: step.task })),
        }, room);
      } catch (error) {
        plan = importPlanForSource(database, room, sourceId);
      }
    }
    if (plan) {
      if (env.CINDY_HOST_IMPORT_LOSE_RESPONSE === '1') {
        database.prepare('UPDATE web_task_imports SET lease_until=0, updated=? WHERE account=? AND op_id=? AND owner=?')
          .run(nowIso(), accountId, operationId, owner);
        return { ok: false, errorCode: 'IMPORT_RESPONSE_LOST', operationId, retry: true };
      }
      // The plan may have been committed before a revocation that happened while the
      // plan response was pending. Preserve it, but never link or return its task id.
      if (!targetAuthorized()) return { ok: false, errorCode: 'TARGET_REVOKED' };
      if (!(await linkMedia(preuploaded.flat().map((block) => block.mediaId))))
        return { ok: false, errorCode: 'IMPORT_LINK_FAILED', operationId };
      if (typeof afterLink === 'function') await afterLink();
      // Re-check the target after the last asynchronous link: a revocation that
      // landed while the final link was in flight must not return the old task id.
      if (!targetAuthorized()) return { ok: false, errorCode: 'TARGET_REVOKED' };
      const done = database.prepare("UPDATE web_task_imports SET state='done', plan_id=?, error=NULL, lease_until=0, updated=? WHERE account=? AND op_id=? AND owner=?")
        .run(plan.id, nowIso(), accountId, operationId, owner);
      if (done.changes === 0) return { ok: false, errorCode: 'IMPORT_FENCED', operationId };
      return { ok: true, taskId: taskIdFor(room, plan.id), operationId, duplicate: false };
    }
    // No plan references the source: compensate exactly the messages written above.
    if (typeof beforeCompensation === 'function') await beforeCompensation();
    try {
      if (env.CINDY_HOST_IMPORT_FAIL_CLEANUP === '1') throw new Error('injected cleanup failure');
      database.exec('BEGIN IMMEDIATE');
      const current = database.prepare('SELECT owner,state FROM web_task_imports WHERE account=? AND op_id=?')
        .get(accountId, operationId);
      if (!current || current.owner !== owner) {
        database.exec('ROLLBACK');
        return { ok: false, errorCode: 'IMPORT_FENCED', operationId };
      }
      const latePlan = importPlanForSource(database, room, sourceId);
      if (latePlan) {
        const adopted = database.prepare("UPDATE web_task_imports SET state='done', plan_id=?, error=NULL, lease_until=0, updated=? WHERE account=? AND op_id=? AND owner=?")
          .run(latePlan.id, nowIso(), accountId, operationId, owner);
        database.exec('COMMIT');
        if (adopted.changes === 0) return { ok: false, errorCode: 'IMPORT_FENCED', operationId };
        if (!targetAuthorized()) return { ok: false, errorCode: 'TARGET_REVOKED' };
        if (!(await linkMessageMedia(JSON.stringify(inserted))))
          return { ok: false, errorCode: 'IMPORT_LINK_FAILED', operationId };
        if (typeof afterLink === 'function') await afterLink();
        if (!targetAuthorized()) return { ok: false, errorCode: 'TARGET_REVOKED' };
        return { ok: true, taskId: taskIdFor(room, latePlan.id), operationId, duplicate: true };
      }
      deleteImportMessages(database, room, inserted);
      database.prepare('DELETE FROM web_task_imports WHERE account=? AND op_id=? AND owner=?')
        .run(accountId, operationId, owner);
      database.exec('COMMIT');
      return { ok: false, errorCode: 'IMPORT_FAILED', operationId };
    } catch (cleanupError) {
      try {
        const marked = database.prepare("UPDATE web_task_imports SET state='cleanup_needed', error=?, lease_until=0, updated=? WHERE account=? AND op_id=? AND owner=?")
          .run(String(cleanupError).slice(0, 300), nowIso(), accountId, operationId, owner);
        if (marked.changes === 0) return { ok: false, errorCode: 'IMPORT_FENCED', operationId };
      } catch { /* reported below; the journal row remains for recovery */ }
      return { ok: false, errorCode: 'IMPORT_CLEANUP_FAILED', operationId };
    }
  } catch (error) {
    console.error('runImport failed', error);
    return { ok: false, errorCode: 'IMPORT_FAILED', operationId };
  } finally {
    database.close();
  }
}
