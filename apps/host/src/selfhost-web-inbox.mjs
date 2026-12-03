/**
 * Per-account Web task inbox over selfhost group plans.
 *
 * A task id names one exact room+plan (`web-plan:<room>:<plan>`), so two accounts or
 * two groups can never collide. Inbox state (pin, snooze, archive) lives only in the
 * operator profile, keyed by the signed-in account; tasks are built only from groups
 * the account can already read. The page cannot create tasks or grants here.
 */
import fs from 'node:fs';
import path from 'node:path';

const TASK_PREFIX = 'web-plan:';
const MAX_OPERATIONS = 500;

export function taskIdFor(roomId, planId) {
  return TASK_PREFIX + roomId + ':' + planId;
}

export function parseTaskId(taskId) {
  if (typeof taskId !== 'string' || !taskId.startsWith(TASK_PREFIX)) return null;
  const rest = taskId.slice(TASK_PREFIX.length);
  const index = rest.indexOf(':');
  if (index <= 0 || index === rest.length - 1) return null;
  const roomId = rest.slice(0, index);
  const planId = rest.slice(index + 1);
  if (!/^[0-9a-f-]{36}$/i.test(roomId) || !/^[\w-]{1,128}$/.test(planId)) return null;
  return { roomId, planId };
}

function planTitle(plan) {
  const steps = Array.isArray(plan.steps) ? plan.steps : [];
  return (typeof plan.request === 'string' && plan.request.trim())
    || (typeof plan.request_text === 'string' && plan.request_text.trim())
    || (typeof steps[0]?.task === 'string' && steps[0].task)
    || (typeof plan.kind === 'string' && plan.kind)
    || '任务';
}

function planPreview(plan) {
  const steps = Array.isArray(plan.steps) ? plan.steps : [];
  const current = steps.find((step) => step.position === plan.currentStep);
  const label = current?.botName || plan.organizerName || '';
  const notes = plan.latestNoteText
    ? '补充：' + plan.latestNoteText
    : (Array.isArray(plan.noteMessageIds) && plan.noteMessageIds.length
      ? '补充 ' + plan.noteMessageIds.length : '');
  return [plan.status, label, current?.task, notes].filter(Boolean).join(' · ');
}

export function sessionRow({ plan, room, accountId, approvedModel, state, now, project }) {
  const id = taskIdFor(room.id, plan.id);
  const meta = state?.tasks?.[id] || {};
  const updatedAt = Number.isFinite(plan.updatedAt) ? plan.updatedAt : now;
  const createdAt = Number.isFinite(plan.createdAt) ? plan.createdAt : updatedAt;
  const directory = project?.directory ?? null;
  let workingDir = directory;
  if (!workingDir) {
    const root = process.env.CINDY_SELFHOST_TASK_ROOT
      || path.join(process.env.CINDY_SELFHOST_PROFILE_DIR || process.cwd(), 'original-web', 'tasks');
    workingDir = path.join(root, String(room.id), String(plan.id));
    fs.mkdirSync(workingDir, { recursive: true, mode: 0o700 });
  }
  return {
    id,
    userId: accountId,
    title: meta.title || planTitle(plan),
    preview: planPreview(plan),
    workingDir,
    projectDir: directory,
    projectKey: project?.projectKey ?? 'selfhost:' + room.id,
    projectName: project?.alias || project?.name || room.name,
    workspaceKind: directory ? 'project' : 'dialogue',
    model: approvedModel || 'selfhost',
    effort: 'high',
    permissionMode: 'ask',
    status: meta.status === 'archived' ? 'archived' : 'active',
    sdkSessionId: null,
    totalTokenUsage: 0,
    totalCostUsd: 0,
    contextTokens: 0,
    contextWindow: 0,
    fastMode: false,
    clearedAt: null,
    pinnedAt: typeof meta.pinnedAt === 'string' ? meta.pinnedAt : null,
    // Progress changes list order, but only a new input wakes a snoozed task.
    lastActivityAt: new Date(updatedAt).toISOString(),
    userSendAt: new Date(Number.isFinite(plan.latestNoteAt) ? Math.max(createdAt, plan.latestNoteAt) : createdAt).toISOString(),
    agentKind: 'cc',
    source: 'selfhost',
    orcaRole: null,
    parentSessionId: null,
    forkedAtMessageId: null,
    worktreePath: null,
    usedProjectContext: false,
    extraDirs: [],
    createdAt: new Date(createdAt).toISOString(),
    updatedAt: new Date(updatedAt).toISOString(),
    archivedAt: meta.archivedAt || null,
    snoozedUntil: meta.snoozedUntil || null,
    snoozedAt: meta.snoozedAt || null,
    roomId: room.id,
    planId: plan.id,
    sourceMessageId: plan.sourceMessageId || null,
    sourceAvailable: Boolean(plan.sourceAvailable),
    noteCount: Array.isArray(plan.noteMessageIds) ? plan.noteMessageIds.length : 0,
    planStatus: plan.status,
    planRevision: plan.revision,
    latestPlanNote: plan.latestNoteId ?? null,
    ...(meta.queued ? { pendingLocalWrite: true } : {}),
  };
}

export function buildTasks({ groups, accountId, approvedModel, state, projects = new Map(), now = Date.now() }) {
  const tasks = [];
  const seen = new Set();
  const allowedRooms = new Set();
  for (const room of Array.isArray(groups) ? groups : []) {
    allowedRooms.add(room.id);
    const plans = Array.isArray(room.plans) ? room.plans : [];
    for (const plan of plans) {
      // Only the plan's own request/steps/note_message_ids are progress. An unrelated
      // room message is never attributed to a task, even when the room has one plan.
      const row = sessionRow({ plan, room, accountId, approvedModel, state,
        project: projects.get(room.id), now });
      tasks.push(row);
      seen.add(row.id);
    }
  }
  // Archived tasks stay visible after their plan leaves the open list.
  for (const [id, meta] of Object.entries(state?.tasks || {})) {
    if (seen.has(id) || meta.status !== 'archived') continue;
    const parsed = parseTaskId(id);
    if (!parsed || !allowedRooms.has(parsed.roomId)) continue;
    const project = projects.get(parsed.roomId);
    tasks.push({
      id, userId: accountId, title: meta.title || '任务', preview: meta.preview || '',
      workingDir: project?.directory ?? null, projectDir: project?.directory ?? null,
      projectKey: project?.projectKey ?? 'selfhost:' + parsed.roomId,
      projectName: project?.alias || project?.name || meta.roomName || '',
      workspaceKind: project?.directory ? 'project' : 'dialogue',
      model: approvedModel || 'selfhost', effort: 'high', permissionMode: 'ask',
      status: 'archived', sdkSessionId: null, totalTokenUsage: 0, totalCostUsd: 0,
      contextTokens: 0, contextWindow: 0, fastMode: false, clearedAt: null,
      pinnedAt: typeof meta.pinnedAt === 'string' ? meta.pinnedAt : null,
      userSendAt: meta.updatedAt || meta.createdAt || new Date(now).toISOString(),
      agentKind: 'cc', source: 'selfhost', orcaRole: null, parentSessionId: null,
      forkedAtMessageId: null, worktreePath: null, usedProjectContext: false, extraDirs: [],
      createdAt: meta.createdAt || new Date(now).toISOString(),
      updatedAt: meta.updatedAt || new Date(now).toISOString(),
      archivedAt: meta.archivedAt || null, snoozedUntil: null, snoozedAt: null,
      latestPlanNote: meta.latestPlanNote ?? null,
      planRevision: meta.planRevision,
      roomId: parsed.roomId, planId: parsed.planId, planStatus: meta.planStatus || 'done',
      sourceMessageId: meta.sourceMessageId || null, sourceAvailable: false,
      noteCount: meta.noteCount || 0,
    });
  }
  return tasks;
}

const ISO_LIMIT = 366 * 24 * 60 * 60 * 1000;

export function validatePatch(patch, now = Date.now()) {
  if (!patch || typeof patch !== 'object' || Array.isArray(patch)) return 'INVALID_PARAMS';
  const allowed = new Set(['status', 'pinnedAt', 'snoozedUntil', 'snoozedAt', 'archivedAt']);
  if (!Object.keys(patch).length) return 'INVALID_PARAMS';
  for (const key of Object.keys(patch)) if (!allowed.has(key)) return 'INVALID_PARAMS';
  if (patch.status !== undefined && !['active', 'archived'].includes(patch.status)) return 'INVALID_PARAMS';
  if (patch.pinnedAt !== undefined && patch.pinnedAt !== null) {
    if (typeof patch.pinnedAt !== 'string' || !Number.isFinite(Date.parse(patch.pinnedAt))) return 'INVALID_PARAMS';
  }
  if (patch.snoozedUntil !== undefined && patch.snoozedUntil !== null) {
    if (typeof patch.snoozedUntil !== 'string') return 'INVALID_PARAMS';
    const ms = Date.parse(patch.snoozedUntil);
    if (!Number.isFinite(ms) || ms <= now || ms > now + ISO_LIMIT) return 'INVALID_PARAMS';
  }
  for (const key of ['snoozedAt', 'archivedAt']) {
    if (patch[key] !== undefined && patch[key] !== null) {
      if (typeof patch[key] !== 'string' || !Number.isFinite(Date.parse(patch[key]))) return 'INVALID_PARAMS';
    }
  }
  return null;
}

export function staleReplay(task, patch, expected) {
  if (expected === undefined) return false;
  return !expected || task.planRevision !== expected.planRevision
    || task.latestPlanNote !== (expected.latestPlanNote ?? null)
    || task.status !== expected.status || task.snoozedUntil !== expected.snoozedUntil
    || (patch.status === 'archived' && (task.planStatus === 'running' || Boolean(task.pinnedAt)));
}

export function applyPatch({ task, meta = {}, patch, now = Date.now() }) {
  const next = { ...meta };
  if (patch.status !== undefined) {
    next.status = patch.status;
    if (patch.status === 'archived') {
      next.archivedAt = patch.archivedAt || new Date(now).toISOString();
      next.snoozedUntil = null;
      next.snoozedAt = null;
      if (patch.pinnedAt === undefined) next.pinnedAt = null;
    } else {
      next.archivedAt = null;
    }
  }
  for (const key of ['pinnedAt', 'snoozedUntil', 'snoozedAt']) {
    if (patch[key] !== undefined) next[key] = patch[key];
    if (key === 'snoozedUntil' && patch.snoozedUntil) {
      next.snoozedAt = patch.snoozedAt || new Date(now).toISOString();
    }
    if (key === 'snoozedUntil' && patch.snoozedUntil === null) next.snoozedAt = null;
  }
  // An archive already confirmed in another window wins over a stale snooze menu.
  if (next.status === 'archived') {
    next.snoozedUntil = null;
    next.snoozedAt = null;
  }
  if (patch.archivedAt !== undefined && patch.status === undefined) next.archivedAt = patch.archivedAt;
  next.latestPlanNote = task?.latestPlanNote ?? null;
  next.planRevision = task?.planRevision ?? meta.planRevision;
  next.title = task?.title || meta.title || '任务';
  next.preview = task?.preview || meta.preview || '';
  next.roomName = task?.projectName || meta.roomName || '';
  next.planStatus = task?.planStatus || meta.planStatus || '';
  next.updatedAt = new Date(now).toISOString();
  next.sourceMessageId = meta.sourceMessageId || task?.sourceMessageId || null;
  next.sourceAvailable = task?.sourceAvailable ?? meta.sourceAvailable ?? false;
  next.noteCount = task?.noteCount ?? meta.noteCount ?? 0;
  if (task?.createdAt) next.createdAt = task.createdAt;
  return next;
}

export function accountState(store, accountId) {
  store.accounts ||= {};
  const account = store.accounts[accountId] || { tasks: {}, operations: {} };
  account.tasks ||= {};
  account.operations ||= {};
  store.accounts[accountId] = account;
  return account;
}

export function rememberOperation(account, operationId, taskId, patch) {
  const fingerprint = JSON.stringify(Object.keys(patch).sort().map(key => [key, patch[key]]));
  if (Object.hasOwn(account.operations, operationId)) {
    const previous = account.operations[operationId];
    if (previous?.taskId === taskId && previous?.fingerprint === fingerprint) return 'duplicate';
    return 'conflict';
  }
  account.operations[operationId] = { taskId, fingerprint };
  const keys = Object.keys(account.operations);
  if (keys.length > MAX_OPERATIONS) {
    for (const key of keys.slice(0, keys.length - MAX_OPERATIONS)) delete account.operations[key];
  }
  return 'new';
}
