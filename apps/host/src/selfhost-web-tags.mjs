/** Account-scoped task tags for synthetic Web task ids (the self-hosted plan id). */
import fs from 'node:fs';
import path from 'node:path';
import { randomUUID } from 'node:crypto';

const COLORS = ['red', 'orange', 'yellow', 'green', 'blue', 'purple', 'gray', 'pink', 'coral', 'teal', 'indigo', 'white'];
const ALLOWED = new Set([...COLORS, 'none']);
const safeAccount = (accountId) => /^[0-9a-f-]{8,64}$/i.test(String(accountId ?? '')) ? accountId : 'account';

function fileFor(profile, accountId) {
  return path.join(profile, 'original-web', 'd07-tags-' + safeAccount(accountId) + '.json');
}

function load(profile, accountId) {
  const file = fileFor(profile, accountId);
  let value = null;
  try { value = JSON.parse(fs.readFileSync(file, 'utf8')); } catch { /* new account */ }
  if (!value || value.schema !== 1 || !Array.isArray(value.tags) || !value.sessions)
    value = { schema: 1, tags: [], sessions: {} };
  return { file, value };
}

function save(store) {
  fs.mkdirSync(path.dirname(store.file), { recursive: true, mode: 0o700 });
  const temporary = store.file + '.' + process.pid + '.' + randomUUID() + '.tmp';
  fs.writeFileSync(temporary, JSON.stringify(store.value, null, 2) + '\n', { mode: 0o600 });
  fs.renameSync(temporary, store.file);
}

const tagView = (row) => ({
  id: row.id, name: row.name, color: row.color, revision: row.revision,
  favoriteOrder: row.favoriteOrder ?? null, ...(row.nameCustomized ? { nameCustomized: true } : {}),
  ...(Number.isInteger(row.sortOrder) ? { sortOrder: row.sortOrder } : {}),
});

function sessionsView(store, ids) {
  return ids.map((sessionId) => {
    const ids = store.value.sessions[sessionId] || [];
    return { sessionId, tags: ids.map((id) => store.value.tags.find((tag) => tag.id === id)).filter(Boolean).map(tagView) };
  });
}

function allTags(store) {
  return store.value.tags.slice().sort((a, b) => (a.sortOrder ?? 0) - (b.sortOrder ?? 0));
}

export function executeTaskTags(profile, accountId, request) {
  const store = load(profile, accountId);
  const result = { tags: allTags(store).map(tagView), sessions: [], supportedColors: COLORS };
  if (!request || typeof request !== 'object') throw new Error('INVALID_PARAMS');
  if (request.action === 'list') return result;
  if (request.action === 'get') {
    const ids = Array.isArray(request.sessionIds) ? request.sessionIds.filter((id) => typeof id === 'string') : [];
    return { ...result, sessions: sessionsView(store, ids) };
  }
  if (request.action === 'create') {
    const name = typeof request.name === 'string' ? request.name.trim() : '';
    if (!name || name.length > 80 || !ALLOWED.has(request.color)) throw new Error('INVALID_PARAMS');
    const tag = { id: request.presetId || randomUUID(), name, color: request.color,
      revision: 1, favoriteOrder: request.favorite ? 0 : null, sortOrder: store.value.tags.length };
    store.value.tags.push(tag);
    save(store);
    return { ...result, tags: allTags(store).map(tagView) };
  }
  if (request.action === 'update') {
    const tag = store.value.tags.find((item) => item.id === request.tagId);
    if (!tag || tag.revision !== request.revision) throw new Error('TAG_REVISION_CONFLICT');
    if (request.name !== undefined) {
      if (typeof request.name !== 'string' || !request.name.trim() || request.name.length > 80) throw new Error('INVALID_PARAMS');
      tag.name = request.name.trim();
      if (request.nameCustomized) tag.nameCustomized = true;
    }
    if (request.color !== undefined) {
      if (!ALLOWED.has(request.color)) throw new Error('INVALID_PARAMS');
      tag.color = request.color;
    }
    if (request.favorite !== undefined) tag.favoriteOrder = request.favorite ? 0 : null;
    tag.revision += 1;
    save(store);
    return { ...result, tags: allTags(store).map(tagView) };
  }
  if (request.action === 'previewDelete') {
    const tag = store.value.tags.find((item) => item.id === request.tagId);
    if (!tag) throw new Error('TAG_NOT_FOUND');
    return { ...result, deletion: { tagId: tag.id, revision: tag.revision, count: Object.values(store.value.sessions).filter((ids) => ids.includes(tag.id)).length } };
  }
  if (request.action === 'delete') {
    const tag = store.value.tags.find((item) => item.id === request.tagId);
    if (!tag) throw new Error('TAG_NOT_FOUND');
    const count = Object.values(store.value.sessions).filter((ids) => ids.includes(tag.id)).length;
    if (tag.revision !== request.revision || count !== request.expectedCount) throw new Error('TAG_REVISION_CONFLICT');
    store.value.tags = store.value.tags.filter((item) => item.id !== tag.id);
    for (const ids of Object.values(store.value.sessions)) {
      const index = ids.indexOf(tag.id);
      if (index >= 0) ids.splice(index, 1);
    }
    save(store);
    return { ...result, tags: allTags(store).map(tagView), deletion: { tagId: tag.id, revision: tag.revision, count } };
  }
  if (request.action === 'attach' || request.action === 'detach') {
    const sessionIds = Array.isArray(request.sessionIds) ? request.sessionIds.filter((id) => typeof id === 'string') : [];
    const tagIds = Array.isArray(request.tagIds) ? request.tagIds.filter((id) => typeof id === 'string') : [];
    for (const tagId of tagIds) if (!store.value.tags.some((tag) => tag.id === tagId)) throw new Error('TAG_NOT_FOUND');
    for (const sessionId of sessionIds) {
      const current = new Set(store.value.sessions[sessionId] || []);
      for (const tagId of tagIds) request.action === 'attach' ? current.add(tagId) : current.delete(tagId);
      store.value.sessions[sessionId] = [...current];
    }
    save(store);
    return { ...result, tags: allTags(store).map(tagView), sessions: sessionsView(store, sessionIds) };
  }
  if (request.action === 'reorder') {
    if (!Array.isArray(request.tagIds) || !Array.isArray(request.expectedOrder)) throw new Error('INVALID_PARAMS');
    const order = new Map(request.tagIds.map((id, index) => [id, index]));
    if (order.size !== store.value.tags.length) throw new Error('INVALID_PARAMS');
    store.value.tags.sort((a, b) => (order.get(a.id) ?? 0) - (order.get(b.id) ?? 0));
    store.value.tags.forEach((tag, index) => { tag.sortOrder = index; });
    save(store);
    return { ...result, tags: allTags(store).map(tagView) };
  }
  if (request.action === 'find') {
    const tags = request.tagId ? store.value.tags.filter((tag) => tag.id === request.tagId) : store.value.tags;
    const offset = Number.isInteger(request.offset) ? Math.max(0, request.offset) : 0;
    const limit = Number.isInteger(request.limit) ? Math.max(1, Math.min(100, request.limit)) : 20;
    return { ...result, tags: tags.slice(offset, offset + limit).map(tagView), hasMore: tags.length > offset + limit };
  }
  throw new Error('UNSUPPORTED_ACTION');
}
