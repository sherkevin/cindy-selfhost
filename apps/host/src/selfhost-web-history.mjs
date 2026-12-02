/**
 * Account-scoped history/search and the portable Web task package.
 *
 * Everything here is built from the groups the signed-in account can already read.
 * A package contains only one task's plan, readable room messages and display names;
 * it never contains tokens, actor ids, credentials or another account's rooms.
 */
export const WEB_TASK_SCHEMA = 'cindy.web-task/1';

function textOf(message) {
  if (typeof message?.content === 'string') return message.content;
  if (Array.isArray(message?.content)) {
    return message.content.filter((block) => block?.type === 'text')
      .map((block) => block.text).join('');
  }
  return '';
}

function matchIndices(haystack, needle) {
  const indices = [];
  if (!needle) return indices;
  const lower = haystack.toLowerCase();
  const lowerNeedle = needle.toLowerCase();
  let from = 0;
  for (;;) {
    const at = lower.indexOf(lowerNeedle, from);
    if (at < 0 || indices.length >= 50) break;
    for (let i = 0; i < lowerNeedle.length; i += 1) indices.push(at + i);
    from = at + Math.max(1, lowerNeedle.length);
  }
  return indices;
}

/** Only messages a plan can prove it owns: its source, real notes, step results,
 * and messages carrying a plan card for that exact plan id. */
export function attributedMessages(group, plan) {
  if (!group || !plan) return [];
  const ids = new Set();
  if (typeof plan.sourceMessageId === 'string' && plan.sourceMessageId) ids.add(plan.sourceMessageId);
  for (const id of Array.isArray(plan.noteMessageIds) ? plan.noteMessageIds : []) ids.add(id);
  for (const step of Array.isArray(plan.steps) ? plan.steps : []) {
    if (typeof step.resultMessageId === 'string' && step.resultMessageId) ids.add(step.resultMessageId);
  }
  return (Array.isArray(group.messages) ? group.messages : []).filter((message) => {
    if (message.id && ids.has(message.id)) return true;
    return message.planId === plan.id;
  });
}

function summary(row, count) {
  return {
    id: row.id,
    title: row.title,
    workingDir: null,
    projectDir: null,
    workspaceKind: 'dialogue',
    agentKind: 'cc',
    status: row.status === 'archived' ? 'archived' : 'active',
    source: 'selfhost',
    orcaRole: null,
    parentSessionId: null,
    userSendAt: null,
    updatedAt: row.updatedAt,
    createdAt: row.createdAt,
    _count: { messages: Number(count) || 0 },
  };
}

export function buildSearchResponse({ groups, rows, query, filters = {}, limit = 24, sortBy = 'relevance' }) {
  const needle = typeof query === 'string' ? query.trim() : '';
  if (!needle) return { query: '', results: [], vectorUsed: false, vectorSkipReason: null, poolCapped: false };
  const wantedStatus = filters.status ?? 'all';
  const results = [];
  for (const group of Array.isArray(groups) ? groups : []) {
    const groupRows = (Array.isArray(rows) ? rows : []).filter((row) => row.roomId === group.id);
    if (groupRows.length === 0) continue;
    for (const row of groupRows) {
      if (wantedStatus !== 'all' && (row.status === 'archived' ? 'archived' : 'active') !== wantedStatus) continue;
      const plan = (Array.isArray(group.plans) ? group.plans : []).find((item) => item.id === row.planId) || null;
      const owned = attributedMessages(group, plan);
      const hits = [];
      for (const message of owned) {
        const text = textOf(message);
        if (!text || !text.toLowerCase().includes(needle.toLowerCase())) continue;
        hits.push({
          messageId: message.id,
          messageClientId: '',
          role: message.authorKind === 'bot' ? 'assistant' : 'user',
          createdAt: new Date(message.sequence ? group.updatedAt ?? Date.now() : Date.now()).toISOString(),
          snippet: text.slice(0, 240),
          preview: text.slice(0, 240),
          score: 1,
          ftsRank: null,
          vectorRank: null,
        });
      }
      const wantedKind = messageKind(row.title, needle);
      const titleHit = row.title.toLowerCase().includes(needle.toLowerCase());
      const contentHits = hits.slice(0, 3);
      if (!titleHit && contentHits.length === 0) continue;
      results.push({
        session: summary(row, owned.length),
        matchKind: titleHit && contentHits.length ? 'both' : titleHit ? 'title' : 'content',
        titleMatchIndices: titleHit ? matchIndices(row.title, needle) : [],
        titleScore: titleHit ? 1 : null,
        contentHit: contentHits[0] ?? null,
        contentHits,
        rankScore: (titleHit ? 2 : 0) + contentHits.length + (wantedKind ? 0.1 : 0),
      });
    }
  }
  results.sort((left, right) => sortBy === 'activityAsc'
    ? Date.parse(left.session.updatedAt) - Date.parse(right.session.updatedAt)
    : sortBy === 'activityDesc'
      ? Date.parse(right.session.updatedAt) - Date.parse(left.session.updatedAt)
      : right.rankScore - left.rankScore);
  return {
    query: needle,
    results: results.slice(0, Math.max(1, Math.min(100, Number(limit) || 24))),
    vectorUsed: false,
    vectorSkipReason: 'keyword-only',
    poolCapped: results.length > limit,
  };
}

function messageKind(title, needle) {
  return title && needle && title.toLowerCase().includes(needle.toLowerCase());
}

export function buildExportPackage({ task, group, exportedAt = new Date().toISOString() }) {
  if (!task || !group) return null;
  const plan = (Array.isArray(group.plans) ? group.plans : []).find((item) => item.id === task.planId) || {};
  const owned = attributedMessages(group, plan);
  const sourceId = plan.sourceMessageId || null;
  const noteIds = new Set(Array.isArray(plan.noteMessageIds) ? plan.noteMessageIds : []);
  const resultIds = new Set((Array.isArray(plan.steps) ? plan.steps : [])
    .map((step) => step.resultMessageId).filter(Boolean));
  const messages = owned
    .map((message) => ({
      seq: Number(message.sequence),
      authorName: typeof message.authorName === 'string' ? message.authorName : '',
      authorKind: message.authorKind === 'bot' ? 'assistant' : (message.authorKind === 'system' ? 'system' : 'user'),
      text: textOf(message),
      createdAt: typeof message.createdAt === 'string' ? message.createdAt : null,
      role: message.id === sourceId ? 'source'
        : noteIds.has(message.id) ? 'note'
          : resultIds.has(message.id) ? 'result' : 'plan',
    }))
    .filter((message) => message.text);
  const steps = (Array.isArray(plan.steps) ? plan.steps : []).map((step) => ({
    position: step.position,
    botName: step.botName || '',
    task: typeof step.task === 'string' ? step.task : '',
    status: step.status,
  }));
  return {
    schema: WEB_TASK_SCHEMA,
    version: 1,
    exportedAt,
    title: task.title,
    request: typeof plan.request === 'string' && plan.request ? plan.request : task.title,
    status: plan.status || task.planStatus || 'unknown',
    roomName: group.name,
    steps,
    notes: Array.isArray(plan.noteMessageIds) ? plan.noteMessageIds.length : 0,
    messageScope: 'attributed-plan-messages',
    messages,
  };
}

const MAX_TEXT = 5000;
const MAX_MESSAGES = 200;

export function validateImportPackage(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return 'INVALID_PACKAGE';
  if (value.schema !== WEB_TASK_SCHEMA || value.version !== 1) return 'UNSUPPORTED_FORMAT';
  const allowed = new Set(['schema', 'version', 'exportedAt', 'title', 'request', 'status',
    'roomName', 'steps', 'notes', 'messageScope', 'messages']);
  if (Object.keys(value).some((key) => !allowed.has(key))) return 'INVALID_PACKAGE';
  if (typeof value.title !== 'string' || !value.title.trim() || value.title.length > 200) return 'INVALID_PACKAGE';
  if (typeof value.request !== 'string' || !value.request.trim() || value.request.length > 8000) return 'INVALID_PACKAGE';
  if (!Array.isArray(value.messages) || value.messages.length > MAX_MESSAGES) return 'INVALID_PACKAGE';
  for (const message of value.messages) {
    if (!message || typeof message !== 'object' || typeof message.text !== 'string'
        || !message.text || message.text.length > MAX_TEXT) return 'INVALID_PACKAGE';
    if (!['user', 'assistant', 'system'].includes(message.authorKind)) return 'INVALID_PACKAGE';
    if (typeof message.authorName !== 'string' || message.authorName.length > 200) return 'INVALID_PACKAGE';
    if (message.role !== undefined && !['source', 'note', 'result', 'plan'].includes(message.role)) return 'INVALID_PACKAGE';
    if (message.seq !== undefined && (!Number.isInteger(message.seq) || message.seq < 0)) return 'INVALID_PACKAGE';
  }
  if (!Array.isArray(value.steps) || value.steps.length > 12) return 'INVALID_PACKAGE';
  for (const step of value.steps) {
    if (!step || typeof step !== 'object' || typeof step.task !== 'string'
        || !step.task || step.task.length > 5000) return 'INVALID_PACKAGE';
    if (step.botName !== undefined && typeof step.botName !== 'string') return 'INVALID_PACKAGE';
  }
  return null;
}


function stableValue(value) {
  if (Array.isArray(value)) return value.map(stableValue);
  if (value && typeof value === 'object') {
    return Object.fromEntries(Object.keys(value).sort().map((key) => [key, stableValue(value[key])]));
  }
  return value;
}

const normalizeText = (value) => String(value ?? '').replace(/\r\n?/g, '\n').trim();

/** Normalized content used for the stable import operation and the dedupe hash. */
export function canonicalImportPackage(value) {
  const canonical = {
    schema: value.schema,
    version: value.version,
    exportedAt: value.exportedAt ?? null,
    title: normalizeText(value.title),
    request: normalizeText(value.request),
    status: value.status ?? null,
    roomName: normalizeText(value.roomName),
    notes: Number(value.notes) || 0,
    messageScope: value.messageScope ?? null,
    steps: (Array.isArray(value.steps) ? value.steps : []).map((step) => ({
      position: Number.isInteger(step.position) ? step.position : 0,
      botName: normalizeText(step.botName),
      task: normalizeText(step.task),
      status: step.status ?? null,
    })),
    messages: (Array.isArray(value.messages) ? value.messages : []).map((message) => ({
      seq: Number.isInteger(message.seq) ? message.seq : 0,
      authorName: normalizeText(message.authorName),
      authorKind: message.authorKind,
      text: normalizeText(message.text),
      createdAt: message.createdAt ?? null,
      role: message.role ?? null,
    })),
  };
  return JSON.stringify(stableValue(canonical));
}
