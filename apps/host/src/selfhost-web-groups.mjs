/**
 * Text-only view of the self-hosted chat API, in the upstream Desktop group's presentation shape.
 *
 * The browser client reuses the Desktop renderer unchanged, so this adapter is the single place
 * where the self-hosted Chat Server's JSON becomes `BotGroupDetail` / `BotGroupMessageView`
 * (packages/maker-shared/src/botGroupChat.ts). It projects the task cards the group product
 * posts — a plan's 安排卡 (`cindy.plan`), a teammate's task card (`cindy.task`) and its live
 * revision — plus the plan list, so the native task/partner surfaces render server state instead
 * of an empty list. Unknown cards stay out of the text body; they are never silently flattened.
 *
 * Everything here is a projection over the server's documented routes; no state is invented.
 */
import fs from 'node:fs';
import path from 'node:path';

const idPattern =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const roomPath = (id) => {
  if (!idPattern.test(id)) throw new Error('INVALID_GROUP_ID');
  return '/v1/conversations/' + id;
};
const isObject = (value) => Boolean(value) && typeof value === 'object' && !Array.isArray(value);
const cardData = (block) => (isObject(block) && isObject(block.data) ? block.data : null);
const cardWithNamespace = (blocks, namespace, revision) =>
  (Array.isArray(blocks) ? blocks : []).find(
    (block) => isObject(block) && block.type === 'card' && block.namespace === namespace
      && (revision === undefined || block.schemaRevision === revision),
  );

const partnerCapabilitiesPath = () => {
  if (process.env.CINDY_SELFHOST_PARTNER_CAPABILITIES) return process.env.CINDY_SELFHOST_PARTNER_CAPABILITIES;
  const profile = process.env.CINDY_SELFHOST_PROFILE_DIR;
  return profile ? path.join(profile, 'original-web', 'partner-capabilities.json') : null;
};
const capabilityText = (value, max = 256) => typeof value === 'string' && value.length > 0 && value.length <= max ? value : null;
function sanitizeModelChain(value) {
  return Array.isArray(value) ? value.slice(0, 4).flatMap((route) => {
    if (!isObject(route)) return [];
    const harness = capabilityText(route.harness, 32);
    const providerId = capabilityText(route.providerId, 256);
    const model = capabilityText(route.model, 256);
    if (!harness || !providerId || !model) return [];
    const row = { harness, providerId, model };
    for (const [key, max] of [['providerName', 256], ['modelName', 256], ['effort', 32]]) {
      const value = capabilityText(route[key], max);
      if (value) row[key] = value;
    }
    if (route.fastMode === true) row.fastMode = true;
    return [row];
  }) : [];
}
function sanitizeCapabilities(input) {
  if (!isObject(input)) return {};
  const chain = sanitizeModelChain(input.modelChain);
  const override = sanitizeModelChain(input.modelChainOverride);
  return {
    ...(chain.length ? { modelChain: chain } : {}),
    ...(override.length ? { modelChainOverride: override } : {}),
  };
}
function readPartnerCapabilities() {
  const file = partnerCapabilitiesPath();
  if (!file) return {};
  try {
    const value = JSON.parse(fs.readFileSync(file, 'utf8'));
    return isObject(value) ? value : {};
  } catch { return {}; }
}
function capabilitiesFor(actorId) {
  const row = readPartnerCapabilities()[actorId];
  return isObject(row) ? sanitizeCapabilities(row) : {};
}
function writePartnerCapabilities(actorId, capabilities) {
  const file = partnerCapabilitiesPath();
  if (!file) throw new Error('PARTNER_CAPABILITIES_PATH_MISSING');
  const all = readPartnerCapabilities();
  const clean = sanitizeCapabilities(capabilities);
  if (Object.keys(clean).length) all[actorId] = clean;
  else delete all[actorId];
  fs.mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 });
  const temporary = file + '.tmp-' + process.pid;
  fs.writeFileSync(temporary, JSON.stringify(all, null, 2) + '\n', { mode: 0o600 });
  fs.renameSync(temporary, file);
  fs.chmodSync(file, 0o600);
}
const TASK_STATES = ['started', 'waiting', 'completed', 'failed', 'cancelled', 'timed-out'];
const LIVE_TASK_STATES = ['running', 'waiting', 'idle', 'failed'];
const clip = (text, max) => {
  const value = String(text ?? '').replace(/\s+/g, ' ').trim();
  if (value.length <= max) return value;
  let end = max - 1;
  const high = value.charCodeAt(end - 1);
  if (high >= 0xd800 && high <= 0xdbff) end -= 1;
  return value.slice(0, end) + '…';
};
const safeUrl = (value) =>
  typeof value === 'string' && /^https:\/\/github\.com\/[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+\/pull\/\d+$/.test(value)
    ? value : undefined;

/** `cindy.task` revision 1: an independent background task started from the group. */
function readTaskCard(block) {
  const data = cardData(block);
  if (!data || !isObject(data.meta) || data.meta.role !== 'delegation-request') return null;
  if (typeof data.state !== 'string' || !TASK_STATES.includes(data.state)) return null;
  if (typeof data.title !== 'string') return null;
  if (data.summary !== undefined && typeof data.summary !== 'string') return null;
  return {
    meta: data.meta,
    state: data.state,
    title: clip(data.title, 120),
    ...(data.summary ? { summary: clip(data.summary, 400) } : {}),
  };
}

/** `cindy.task` revision 2: an ordinary task opened from a group request. */
function readLiveTaskCard(block) {
  const data = cardData(block);
  if (!data) return null;
  if (typeof data.taskId !== 'string' || !/^[\w-]{1,128}$/.test(data.taskId)) return null;
  if (data.deviceId !== null && (typeof data.deviceId !== 'string' || !/^[\w.:-]{1,128}$/.test(data.deviceId))) return null;
  if (typeof data.state !== 'string' || !LIVE_TASK_STATES.includes(data.state)) return null;
  if (typeof data.title !== 'string' || typeof data.requesterName !== 'string' || typeof data.botName !== 'string') return null;
  const prUrl = safeUrl(data.prUrl);
  return {
    taskId: data.taskId,
    deviceId: data.deviceId,
    title: clip(data.title, 120),
    state: data.state,
    requesterName: clip(data.requesterName, 80),
    botName: clip(data.botName, 80),
    ...(prUrl ? { prUrl } : {}),
    ...(typeof data.summary === 'string' && clip(data.summary, 80) ? { summary: clip(data.summary, 80) } : {}),
  };
}

/** `cindy.quote` revision 1: 引用回复. */
function readQuoteCard(block) {
  const data = cardData(block);
  if (!data) return null;
  if (typeof data.messageId !== 'string' || typeof data.authorName !== 'string'
    || (data.authorKind !== 'user' && data.authorKind !== 'bot')
    || typeof data.excerpt !== 'string') return null;
  return {
    messageId: data.messageId,
    authorName: data.authorName,
    authorKind: data.authorKind,
    excerpt: data.excerpt,
    attachmentCount: Number.isInteger(data.attachmentCount) ? data.attachmentCount : 0,
    ...(typeof data.attachmentName === 'string' ? { attachmentName: data.attachmentName } : {}),
    sequence: typeof data.seq === 'string' && /^\d+$/.test(data.seq) ? Number(data.seq) : null,
    ...(data.originalDeleted === true ? { originalDeleted: true } : {}),
  };
}

/** `cindy.work-record` revision 1: a public locator for one execution's private process. */
function readProcessCard(block) {
  const data = cardData(block);
  if (!data || !['groupId', 'executionId', 'sessionId', 'clientId'].every(
    (key) => typeof data[key] === 'string' && data[key].length > 0 && data[key].length <= 500)) return null;
  return {
    groupId: data.groupId,
    executionId: data.executionId,
    sessionId: data.sessionId,
    clientId: data.clientId,
    ...(typeof data.deviceId === 'string' && data.deviceId ? { deviceId: data.deviceId } : {}),
    ...(typeof data.durationMs === 'number' && data.durationMs >= 0 ? { durationMs: data.durationMs } : {}),
  };
}

const memberName = (members, id) => {
  const row = members.find((m) => m.id === id);
  return row ? row.displayName || row.name : '';
};

/** The profile row `normalizeDbProfile` (renderer/features/bots/botStore.ts) expects. */
const companionImportResults = new Map();
function avatarMime(value) {
  const raw = value.startsWith('data:image/') ? value.slice(value.indexOf(',') + 1) : value;
  const head = Buffer.from(raw.slice(0, 32), 'base64');
  if (head[0] === 0xff && head[1] === 0xd8 && head[2] === 0xff) return 'jpeg';
  if (head.subarray(0, 4).toString('hex') === '89504e47') return 'png';
  if (head.subarray(0, 4).toString('ascii') === 'RIFF'
      && head.subarray(8, 12).toString('ascii') === 'WEBP') return 'webp';
  throw new Error('UNSUPPORTED_AVATAR');
}
const dataAvatar = (value) => {
  if (typeof value !== 'string') throw new Error('UNSUPPORTED_AVATAR');
  const raw = value.startsWith('data:image/') ? value.slice(value.indexOf(',') + 1) : value;
  return `data:image/${avatarMime(value)};base64,${raw}`;
};
function companionSource() {
  const root = process.env.CINDY_SELFHOST_IMPORT_DIR;
  if (!root) return null;
  const file = path.join(root, 'source.json');
  const manifest = JSON.parse(fs.readFileSync(file, 'utf8'));
  if (!manifest || typeof manifest.name !== 'string' || !manifest.name.trim()) throw new Error('INVALID_IMPORT_SOURCE');
  const externalId = typeof manifest.externalId === 'string' && manifest.externalId
    ? manifest.externalId : 'synthetic:' + manifest.name.trim();
  return { root, manifest, externalId,
    source: { id: 'synthetic-directory', kind: 'openclaw', name: manifest.name.trim() } };
}
function partnerRow(actor, local) {
  const avatar = actor.avatar || local?.avatar || '🤖';
  return {
    id: actor.id,
    name: actor.name,
    description: typeof local?.description === 'string' ? local.description : '',
    avatar,
    avatarColor: typeof local?.avatarColor === 'string' ? local.avatarColor : 'violet',
    enabled: actor.disabled !== true,
    hiddenAt: null,
    pinnedAt: null,
    failureReason: null,
    needsAttention: false,
    status: actor.disabled ? 'archived' : 'active',
    skills: [],
    capabilities: local?.capabilities ?? capabilitiesFor(actor.id),
    canonicalSessionId: local?.canonicalSessionId,
    homeDir: null,
    lastMessagePreview: null,
    lastMessageAt: null,
    lastMessageRole: null,
    createdAt: 0,
  };
}

function member(m, self) {
  return {
    botId: m.id,
    actorId: m.id,
    name: m.name,
    displayName: m.displayName || m.name,
    avatar: m.avatar || '',
    avatarColor: '#52768d',
    role: m.role,
    status: m.state === 'joined' ? 'active' : 'missing',
    actorKind: m.kind,
    ownerActorId: m.ownerActorId,
    ownerName: m.ownerName,
    homeDeviceId: m.homeDeviceId ?? null,
    groupAvatar: m.groupAvatar ?? null,
    guestAccess: m.guestAccess,
    accessRevision: m.accessRevision,
    ...(m.assistant ? { assistant: true } : {}),
    isSelf: m.id === self,
    isOwned: m.ownerActorId === self,
  };
}

/** Text the reader sees: text blocks only; cards render through their own fields. */
function messageText(blocks) {
  return (Array.isArray(blocks) ? blocks : [])
    .filter((block) => isObject(block) && block.type === 'text' && typeof block.text === 'string')
    .map((block) => block.text)
    .join('\n');
}

/** One same-origin byte URL; the Host checks the signed-in member on every read. */
function mediaPath(roomId, mediaId, name) {
  return '/selfhost-web/media/' + encodeURIComponent(roomId) + '/' + encodeURIComponent(mediaId)
    + '/' + encodeURIComponent(name || 'attachment');
}

function mediaCategory(mime, name) {
  const type = typeof mime === 'string' ? mime.toLowerCase() : '';
  if (type.startsWith('image/')) return 'image';
  if (type === 'application/pdf' || /\.pdf$/i.test(name || '')) return 'pdf';
  if (type.startsWith('text/')) return 'text';
  if (/\.(docx?|xlsx?|pptx?|odt|ods|odp)$/i.test(name || '')) return 'office';
  return 'file';
}

/** A message's media blocks as the upstream attachment view; names come from the
 * media metadata route, never from the sender's filename. */
function mediaAttachments(blocks, roomId, media = {}) {
  return (Array.isArray(blocks) ? blocks : [])
    .filter((block) => isObject(block) && block.type === 'media'
      && typeof block.mediaId === 'string' && idPattern.test(block.mediaId))
    .map((block) => {
      const meta = media[block.mediaId];
      if (!meta) {
        return {
          id: block.mediaId, name: '附件', category: 'file',
          mimeType: 'application/octet-stream', size: 0, url: null, path: null,
          state: 'unavailable',
        };
      }
      const name = typeof meta.name === 'string' ? meta.name : '附件';
      const mimeType = typeof meta.type === 'string' ? meta.type : 'application/octet-stream';
      const category = mediaCategory(mimeType, name);
      const url = mediaPath(roomId, block.mediaId, name);
      return {
        id: block.mediaId,
        name,
        category,
        mimeType,
        size: Number.isSafeInteger(meta.size) ? meta.size : 0,
        url: category === 'image' ? url : null,
        path: url,
      };
    });
}

/** Fetch the metadata needed to render media blocks; one failed read leaves the
 * attachment visibly unavailable instead of dropping it or failing the room. */
async function loadMedia(request, roomId, rows) {
  const ids = new Set();
  for (const row of Array.isArray(rows) ? rows : []) {
    for (const block of Array.isArray(row?.content) ? row.content : []) {
      if (isObject(block) && block.type === 'media' && typeof block.mediaId === 'string'
        && idPattern.test(block.mediaId)) ids.add(block.mediaId);
    }
  }
  const media = {};
  await Promise.all([...ids].map(async (id) => {
    try {
      const meta = await request(roomPath(roomId) + '/media/' + id);
      if (isObject(meta)) media[id] = meta;
    } catch { /* the attachment stays unavailable */ }
  }));
  return media;
}

function message(m, self, members, roomId, media) {
  const blocks = Array.isArray(m.content) ? m.content : [];
  const planCard = cardWithNamespace(blocks, 'cindy.plan');
  const planData = cardData(planCard);
  const task = blocks.map(readTaskCard).find(Boolean) ?? null;
  const liveTask = blocks.map(readLiveTaskCard).find(Boolean) ?? null;
  const quote = readQuoteCard(cardWithNamespace(blocks, 'cindy.quote', 1));
  const process = readProcessCard(cardWithNamespace(blocks, 'cindy.work-record', 1));
  const author = members.find((row) => row.id === m.authorId);
  const liveMember = members.find((row) => row.id === m.authorId);
  const mentionsAll = m.mentionsAll === true || m.mentionAudience === 'humans' || m.mentionAudience === 'everyone';
  const allBots = m.mentionAudience === 'bots' || m.mentionAudience === 'everyone';
  return {
    id: m.id,
    sequence: Number(m.seq),
    serverSequence: String(m.seq),
    // The renderer draws the 安排卡 only for `kind: 'plan'` (BotGroupTimelineItem).
    kind: planCard ? 'plan' : 'message',
    authorKind: m.author?.kind === 'bot' ? 'bot' : (m.author?.kind === 'system' ? 'system' : 'user'),
    authorName: m.author?.name || (author ? author.displayName || author.name : ''),
    authorBotId: m.authorId,
    isSelf: m.authorId === self,
    content: messageText(blocks),
    mentions: { all: mentionsAll, ...(allBots ? { allBots: true } : {}), botIds: Array.isArray(m.mentions) ? m.mentions : [] },
    noticeCode: null,
    planId: typeof planData?.planId === 'string' ? planData.planId : null,
    files: [],
    attachments: mediaAttachments(blocks, roomId, media),
    ...(quote ? { quote } : {}),
    ...(task ? { task } : {}),
    ...(process ? { process } : {}),
    ...(liveTask ? {
      liveTask: {
        ...liveTask,
        ...(liveMember?.ownerActorId === self ? { openable: true } : {}),
        ...(liveTask.deviceId === null ? { here: true } : {}),
      },
    } : {}),
    reactions: Array.isArray(m.reactions) ? m.reactions : [],
    createdAt: Date.parse(m.createdAt),
    threadRootId: m.threadRootId ?? null,
    replyCount: m.replyCount || 0,
    ...(m.deleted ? { deleted: true } : {}),
    ...(m.actingFor ? { actingFor: m.actingFor } : {}),
  };
}

/** Thread list + unread projection for the in-chat 话题 panel. */
function threadProjection(snapshot, rows, self, members) {
  const reads = Array.isArray(snapshot.reads) ? snapshot.reads : null;
  const pool = new Map();
  for (const m of [...(snapshot.messages || []), ...(rows || [])]) {
    if (m && typeof m.id === 'string' && !pool.has(m.id)) pool.set(m.id, m);
  }
  const all = [...pool.values()].sort((a, b) => Number(a.seq) - Number(b.seq));
  const authorName = (m) => m.author?.name || memberName(members, m.authorId) || '';
  const readFor = (rootId) => reads?.find((row) => row.thread_key === rootId)?.read_seq ?? '0';
  const unreadFor = (rootId) => {
    const read = BigInt(readFor(rootId));
    const unread = all.filter((m) => m.threadRootId === rootId && !m.deleted
      && m.authorId !== self && BigInt(m.seq) > read);
    const mentioned = unread.some((m) => Array.isArray(m.mentions) && m.mentions.includes(self));
    const latest = unread.reduce((max, m) => Math.max(max, Number(m.seq)), 0);
    return { count: unread.length, mentioned, ...(unread.length ? { latest } : {}) };
  };
  const previewFor = (rootId) => {
    const replies = all.filter((m) => m.threadRootId === rootId && !m.deleted && m.authorId)
      .sort((a, b) => Number(b.seq) - Number(a.seq));
    if (!replies.length) return undefined;
    const seen = new Set();
    return {
      replies: replies.slice(0, 2).reverse().map((m) => ({
        id: m.id, authorKind: m.author?.kind === 'bot' ? 'bot' : 'user',
        authorBotId: m.authorId, authorName: authorName(m), isSelf: m.authorId === self,
        text: messageText(m.content), attachments: mediaAttachments(m.content, snapshot.room.id), createdAt: Date.parse(m.createdAt),
      })),
      responders: replies.filter((m) => { if (seen.has(m.authorId)) return false; seen.add(m.authorId); return true; })
        .slice(0, 3).reverse().map((m) => ({ id: m.id, authorBotId: m.authorId, authorName: authorName(m) })),
    };
  };
  const rootIds = new Set();
  for (const m of all) {
    if (m.threadRootId) rootIds.add(m.threadRootId);
    else if (Number(m.replyCount) > 0) rootIds.add(m.id);
  }
  for (const read of reads || []) if (read.thread_key !== 'main' && pool.has(read.thread_key)) rootIds.add(read.thread_key);
  const summaries = [];
  for (const rootId of rootIds) {
    const root = pool.get(rootId);
    const replies = all.filter((m) => m.threadRootId === rootId && !m.deleted && m.authorId)
      .sort((a, b) => Number(b.seq) - Number(a.seq));
    if (root?.deleted) continue;
    if (root && !Number(root.replyCount) && !replies.length) continue;
    const mention = [...(root ? [root] : []), ...replies].filter((m) => !m.deleted
      && m.authorId !== self && Array.isArray(m.mentions) && m.mentions.includes(self))
      .sort((a, b) => Number(b.seq) - Number(a.seq))[0];
    const latest = replies[0];
    summaries.push({
      rootId, rootAuthorName: root ? authorName(root) : '', rootAuthorBotId: root?.authorId ?? null,
      rootText: root ? messageText(root.content) : '', ...(root?.createdAt ? { rootCreatedAt: Date.parse(root.createdAt) } : {}),
      replyCount: Math.max(Number(root?.replyCount) || 0, replies.length),
      unread: unreadFor(rootId),
      following: reads?.find((row) => row.thread_key === rootId)?.following === true,
      ...([root, ...replies].some((m) => m?.authorId === self) ? { participated: true } : {}),
      ...(mention ? { mentionedMe: true, lastMention: { messageId: mention.id, authorName: authorName(mention),
        text: messageText(mention.content), createdAt: Date.parse(mention.createdAt) } } : {}),
      ...(previewFor(rootId)?.responders ? { responders: previewFor(rootId).responders } : {}),
      lastReply: latest ? { authorName: authorName(latest), text: messageText(latest.content), createdAt: Date.parse(latest.createdAt) } : null,
    });
  }
  summaries.sort((a, b) => Number(b.unread.count > 0) - Number(a.unread.count > 0)
    || (b.lastReply?.createdAt ?? b.rootCreatedAt ?? 0) - (a.lastReply?.createdAt ?? a.rootCreatedAt ?? 0));
  const mainRead = BigInt(readFor('main'));
  const mainUnread = reads ? all.filter((m) => !m.threadRootId && !m.deleted && m.authorId !== self && BigInt(m.seq) > mainRead) : [];
  const mainMentioned = mainUnread.some((m) => Array.isArray(m.mentions) && m.mentions.includes(self));
  return {
    threads: reads ? summaries : null,
    previews: new Map(summaries.map((s) => [s.rootId, previewFor(s.rootId)])),
    unreads: new Map(summaries.map((s) => [s.rootId, s.unread])),
    serverUnread: reads ? { count: mainUnread.length + summaries.reduce((n, s) => n + s.unread.count, 0),
      mentioned: mainMentioned || summaries.some((s) => s.unread.mentioned) } : null,
  };
}

function planStep(step, members) {
  return {
    position: step.position,
    botId: step.botId,
    botName: step.botName || memberName(members, step.botId),
    task: step.task,
    status: step.lastExecution?.status === 'cancelled' ? 'cancelled' : step.status,
    resultMessageId: step.resultMessageId ?? null,
    ...(step.activeExecution ? { executionId: step.activeExecution.id, executionStatus: step.activeExecution.status,
      executionPaused: step.activeExecution.paused === true }
      : step.lastExecution ? { executionId: step.lastExecution.id, executionStatus: step.lastExecution.status,
        executionPaused: step.lastExecution.paused === true } : {}),
  };
}

function planView(plan, self, members, roomRole, messages = []) {
  const canManage = plan.creator_id === self || roomRole === 'owner' || roomRole === 'admin';
  const latestNoteId = plan.note_message_ids?.at(-1) ?? null;
  const latestNote = latestNoteId && messages.find(m => (m.id || m.messageId) === latestNoteId);
  return {
    id: plan.id,
    revision: plan.revision,
    status: plan.status,
    latestNoteId,
    latestNoteAt: latestNote && !latestNote.deleted ? Date.parse(latestNote.createdAt) : null,
    noteMessageIds: Array.isArray(plan.note_message_ids) ? plan.note_message_ids : [],
    latestNoteText: (() => {
      const ids = Array.isArray(plan.note_message_ids) ? plan.note_message_ids : [];
      for (let index = ids.length - 1; index >= 0; index -= 1) {
        const found = messages.find((message) => (message.id || message.messageId) === ids[index]);
        const text = typeof found?.content === 'string' ? found.content
          : Array.isArray(found?.content)
            ? found.content.filter((block) => block?.type === 'text').map((block) => block.text).join('')
            : found?.preview;
        if (typeof text === 'string' && text.trim()) return text.trim().slice(0, 120);
      }
      return '';
    })(),
    sourceMessageId: plan.source_message_id ?? null,
    sourceAvailable: Boolean(plan.source_message_id) && messages.some(
      (message) => (message.id || message.messageId) === plan.source_message_id && !message.deleted),
    request: typeof plan.request === 'string' ? plan.request : (plan.request_text || ''),
    organizerBotId: plan.organizer_id,
    organizerName: memberName(members, plan.organizer_id),
    // The server reports one current attempt at plan level; the renderer reads it on the step.
    steps: (plan.steps || []).map((step) => planStep(
      step.position === plan.current_step
        ? { ...step, activeExecution: plan.activeExecution, lastExecution: plan.lastExecution }
        : step,
      members,
    )),
    currentStep: plan.current_step ?? null,
    workDir: null,
    branch: null,
    kind: plan.kind,
    canManage,
    canStop: plan.creator_id === self,
    canAdd: canManage,
    ...(plan.supportsPendingSkip ? { supportsPendingSkip: true } : {}),
    createdAt: Date.parse(plan.created_at),
    updatedAt: Date.parse(plan.updated_at),
  };
}

function openPlanView(plan) {
  if (!['proposed', 'running', 'waiting'].includes(plan.status)) return null;
  const steps = plan.steps || [];
  const current = plan.current_step;
  const step = current === null || current === undefined ? null : steps[current];
  return {
    id: plan.id,
    status: plan.status,
    currentStep: current ?? null,
    stepCount: steps.length,
    currentBotName: step?.botName ?? null,
    currentStepStatus: step?.status ?? null,
    kind: plan.kind,
  };
}

function project(snapshot, latest, self, limit, plans = [], media = {}) {
  const room = snapshot.room;
  const members = snapshot.members || [];
  const rows = latest
    .map((m) => message(m, self, members, room.id, media))
    .sort((a, b) => a.sequence - b.sequence);
  const last = rows.at(-1);
  const mainRead = (snapshot.reads || []).find((r) => r.thread_key === 'main');
  const projectedPlans = (plans || []).map((plan) => planView(plan, self, members, room.role,
      latest || []));
  const openPlan = (plans || []).map(openPlanView).find(Boolean) ?? null;
  const threadView = threadProjection(snapshot, latest, self, members);
  for (const view of rows) {
    if (view.threadRootId) continue;
    const preview = threadView.previews.get(view.id);
    if (preview) view.threadPreview = preview;
    if (threadView.unreads.has(view.id)) view.threadUnread = threadView.unreads.get(view.id);
  }
  return {
    selfhostCursor: snapshot.cursor,
    id: room.id,
    name: room.name,
    conversationKind: 'group',
    serverBacked: true,
    selfActorId: self,
    replyMode: room.response_mode,
    speakingMode: room.speaking_mode,
    archived: room.archived,
    topic: room.topic,
    description: room.description,
    revision: room.revision,
    organizerBotId: null,
    projectDir: null,
    supportsGroupProject: false,
    supportsGroupAssistant: true,
    assistantEnabled: room.assistant === true,
    supportsNotificationSettings: true,
    ...(mainRead?.notification_scope
      ? { notificationMode: mainRead.muted ? 'none' : mainRead.notification_scope, notificationModeInherited: false }
      : {}),
    ...(room.allow_member_invites === undefined ? {} : { allowMemberInvites: room.allow_member_invites }),
    members: members.map((m) => member(m, self)),
    speakingBotIds: [],
    planningBotId: null,
    openPlan,
    lastMessage: last
      ? {
          messageId: last.id,
          authorKind: last.authorKind,
          authorName: last.authorName,
          preview: last.content || last.task?.title || last.liveTask?.title || '',
          isSelf: last.isSelf,
          createdAt: last.createdAt,
          threadRootId: last.threadRootId,
        }
      : null,
    createdAt: Date.parse(room.created_at),
    updatedAt: Date.parse(room.updated_at),
    messages: rows,
    hasMoreBefore: rows.length === limit && rows[0]?.sequence > 1,
    pageOldestSequence: rows[0]?.sequence,
    pageNewestSequence: rows.at(-1)?.sequence,
    readSequence: mainRead?.read_seq || '0',
    ...(threadView.threads ? { threads: threadView.threads } : {}),
    ...(threadView.serverUnread ? { serverUnread: threadView.serverUnread } : {}),
    round: { status: 'idle', speakers: [], canStop: false, canContinue: false },
    plans: projectedPlans,
  };
}

/** Server errors answer `{error:{code}}`; the Desktop client reads a stable code. */
function failure(error) {
  const code = typeof error?.code === 'string' ? error.code : 'INTERNAL';
  return { ok: false, errorCode: code, message: error instanceof Error ? error.message : 'Chat action failed' };
}

const ATTACHMENT_MAX = 20;
const ATTACHMENT_MAX_BYTES = 100 * 1024 * 1024;

/** Bytes from the browser bridge's base64 (or a data: URL), never a host path. */
function attachmentBytes(attachment) {
  if (!isObject(attachment)) return null;
  const raw = typeof attachment.base64 === 'string'
    ? attachment.base64
    : typeof attachment.url === 'string' && attachment.url.startsWith('data:')
      ? attachment.url
      : null;
  if (!raw) return null;
  const comma = raw.startsWith('data:') ? raw.indexOf(',') : -1;
  const encoded = comma >= 0 ? raw.slice(comma + 1) : raw;
  if (!encoded || encoded.length > Math.ceil(ATTACHMENT_MAX_BYTES * 4 / 3) + 8
    || !/^[A-Za-z0-9+/]*={0,2}$/.test(encoded)) return null;
  const bytes = Buffer.from(encoded, 'base64');
  return bytes.length > 0 && bytes.length <= ATTACHMENT_MAX_BYTES ? bytes : null;
}

/** Reserve, upload and seal one attachment with the signed-in account's token. */
async function uploadAttachment(request, roomId, clientId, attachment, index) {
  const bytes = attachmentBytes(attachment);
  if (!bytes) throw new Error('ATTACHMENT_BYTES_REQUIRED');
  const name = typeof attachment.name === 'string' && attachment.name.trim()
    ? attachment.name.slice(0, 255) : 'attachment';
  const mime = typeof attachment.mimeType === 'string' && attachment.mimeType
    ? attachment.mimeType.slice(0, 255) : 'application/octet-stream';
  const operationId = String(clientId) + ':att:' + index;
  const reserved = await request(roomPath(roomId) + '/media', 'POST',
    { operationId, name, type: mime, size: bytes.length });
  if (!reserved || typeof reserved.id !== 'string' || typeof reserved.uploadUrl !== 'string')
    throw new Error('ATTACHMENT_RESERVE_FAILED');
  const put = await fetch(reserved.uploadUrl, {
    method: 'PUT', headers: { 'content-type': mime }, body: bytes,
    signal: AbortSignal.timeout(60000),
  });
  if (!put.ok) throw new Error('ATTACHMENT_UPLOAD_FAILED');
  await request(roomPath(roomId) + '/media/' + reserved.id + '/complete', 'POST', { operationId });
  return { type: 'media', mediaId: reserved.id };
}

async function plansFor(request, room) {
  try {
    return await request(roomPath(room) + '/plans');
  } catch {
    // A server without the plans route keeps the group readable; the task list stays empty.
    return [];
  }
}

export async function groupAction(action, args, account, request) {
  const limit = 100;
  const self = account.id;
  try {
    if (action === 'groups') {
      const all = [];
      let after = '';
      do {
        const page = await request(
          '/v1/conversations?limit=100&after=' + encodeURIComponent(after),
        );
        for (const room of page) {
          const snap = await request(roomPath(room.id) + '/snapshot');
          const plans = await plansFor(request, room.id);
          const media = await loadMedia(request, room.id, snap.messages);
          all.push(project(snap, snap.messages, self, limit, plans, media));
        }
        const next = page.at(-1)?.id;
        if (page.length < 100) break;
        if (!next || next === after) throw new Error('INVALID_CURSOR');
        after = next;
      } while (true);
      return { ok: true, groups: all };
    }
    if (action === 'group') {
      const [id, options] = args;
      const path = roomPath(id),
        snap = await request(path + '/snapshot');
      const before = options?.beforeSequence;
      if (before !== undefined && (!Number.isSafeInteger(before) || before < 1))
        throw new Error('INVALID_CURSOR');
      const rows =
        before === undefined
          ? snap.messages
          : await request(
              path + '/messages?before=' + before + '&limit=' + limit,
            );
      const plans = await plansFor(request, id);
      const media = await loadMedia(request, id, rows);
      return { ok: true, group: project(snap, rows, self, limit, plans, media) };
    }
    if (action === 'send') {
      const [input] = args;
      if (
        !input ||
        typeof input.text !== 'string' ||
        !input.clientId ||
        !Array.isArray(input.mentions?.botIds) ||
        (input.attachments !== undefined && !Array.isArray(input.attachments)) ||
        input.quote
      )
        return { ok: false, errorCode: 'UNSUPPORTED_CAPABILITY' };
      const mentions = input.mentions.botIds;
      const all = input.mentions.all === true;
      const allBots = input.mentions.allBots === true;
      const attachments = input.attachments || [];
      if (attachments.length > ATTACHMENT_MAX) return { ok: false, errorCode: 'INVALID_PARAMS' };
      const mediaBlocks = [];
      try {
        for (const [index, attachment] of attachments.entries()) {
          mediaBlocks.push(await uploadAttachment(request, input.groupId, input.clientId, attachment, index));
        }
      } catch {
        return { ok: false, errorCode: 'ATTACHMENT_UPLOAD_FAILED' };
      }
      const content = [
        ...(input.text ? [{ type: 'text', text: input.text }] : []),
        ...mediaBlocks,
      ];
      if (content.length === 0) return { ok: false, errorCode: 'INVALID_PARAMS' };
      const body = {
        operationId: input.clientId,
        content,
        mentions,
        ...(all || allBots
          ? { mentionsAll: true, mentionAudience: all && allBots ? 'everyone' : allBots ? 'bots' : 'humans' }
          : {}),
      };
      // 「+」→ 安排分工 asks for an arrangement; the self-hosted server records the hold and
      // answers it through plans, exactly as the pinned client expects.
      if (input.division) body.deferExecution = true;
      const posted = await request(roomPath(input.groupId) + '/messages', 'POST', body);
      return { ok: true, messageId: posted.id };
    }
    if (action === 'reply') {
      const [input] = args;
      const posted = await request(roomPath(input.groupId) + '/messages', 'POST', {
        operationId: input.clientId,
        content: [{ type: 'text', text: input.text }],
        mentions: input.mentions?.botIds ?? [],
        threadRootId: input.rootId,
      });
      return { ok: true, messageId: posted.id };
    }
    if (action === 'read') {
      const [input] = args;
      const posted = await request(roomPath(input.groupId) + '/read', 'POST', {
        operationId: crypto.randomUUID(),
        readSeq: input.readSeq,
        threadRootId: input.threadRootId || null,
      });
      return { ok: true, ...posted };
    }
    if (action === 'createGroup') {
      const [input] = args;
      const posted = await request('/v1/conversations', 'POST', {
        kind: 'group',
        operationId: input.operationId || crypto.randomUUID(),
        name: input.name,
        participants: input.botIds,
      });
      return { ok: true, groupId: posted.id };
    }
    if (action === 'updateGroup') {
      const [input] = args;
      const patch = { operationId: input.operationId || crypto.randomUUID() };
      for (const [from, to] of [
        ['name', 'name'], ['topic', 'topic'], ['description', 'description'],
        ['replyMode', 'responseMode'], ['speakingMode', 'speakingMode'],
        ['allowMemberInvites', 'allowMemberInvites'], ['archived', 'archived'],
        ['expectedRevision', 'expectedRevision'],
      ]) {
        if (input[from] !== undefined) patch[to] = input[from];
      }
      return { ok: true, ...(await request(roomPath(input.groupId), 'PATCH', patch)) };
    }
    if (action === 'ownedBots') {
      const actors = await request('/v1/actors');
      return {
        ok: true,
        bots: (Array.isArray(actors) ? actors : [])
          .filter((actor) => actor.kind === 'bot')
          .map((actor) => ({
            actorId: actor.id,
            botId: actor.externalId || actor.id,
            name: actor.name,
            avatar: actor.avatar ?? null,
            homeDeviceId: actor.homeDeviceId ?? null,
            enabled: actor.disabled !== true,
            disabled: actor.disabled === true,
            status: actor.disabled ? 'archived' : 'active',
            capabilities: capabilitiesFor(actor.id),
          })),
      };
    }
    // Partner management (B01): the renderer reads the same profile rows the Desktop's local
    // database projects. The Chat Server's actors are the partners; profile name/avatar live
    // in actor_profiles and the home computer in actors.home_device.
    if (action === 'createPartner') {
      const [input] = args;
      const actor = await request('/v1/actors', 'POST', {
        kind: 'bot',
        externalId: String(input.id),
        name: input.name,
        operationId: 'create-partner:' + input.id,
      });
      if (input.avatarImageBase64 !== undefined || input.avatar !== undefined) {
        await request('/v1/actors/' + actor.id + '/profile', 'POST', {
          name: typeof input.name === 'string' ? input.name : actor.name,
          avatar: input.avatarImageBase64 !== undefined ? dataAvatar(input.avatarImageBase64) : input.avatar,
          avatarSource: null,
        });
      }
      if (input.capabilities !== undefined) writePartnerCapabilities(actor.id, input.capabilities);
      return { ok: true, partner: partnerRow((await request('/v1/actors')).find((row) => row.id === actor.id) || actor) };
    }
    if (action === 'getPartner') {
      const [botId] = args;
      const actors = await request('/v1/actors');
      const actor = (Array.isArray(actors) ? actors : []).find((row) => row.kind === 'bot' && row.id === botId);
      if (!actor) return { ok: false, errorCode: 'NOT_FOUND' };
      return { ok: true, partner: partnerRow(actor) };
    }
    if (action === 'updatePartner') {
      const [input] = args;
      const actors = await request('/v1/actors');
      const actor = (Array.isArray(actors) ? actors : []).find((row) => row.kind === 'bot' && row.id === input.id);
      if (!actor) return { ok: false, errorCode: 'NOT_FOUND' };
      let updated = actor;
      const nextName = typeof input.name === 'string' ? input.name : actor.name;
      const nextAvatar = input.avatarImageBase64 !== undefined ? dataAvatar(input.avatarImageBase64)
        : typeof input.avatar === 'string' ? input.avatar : actor.avatar;
      if (nextName !== actor.name || nextAvatar !== actor.avatar) {
        updated = await request('/v1/actors/' + input.id + '/profile', 'POST', {
          name: nextName, avatar: nextAvatar ?? null, avatarSource: null,
        });
      }
      if (input.enabled !== undefined) {
        await request('/v1/actors/' + input.id, 'PATCH', {
          homeDeviceId: actor.homeDeviceId ?? null,
          expectedHomeDeviceId: actor.homeDeviceId ?? null,
          disabled: input.enabled === false,
        });
        const actorsAfter = await request('/v1/actors');
        updated = (Array.isArray(actorsAfter) ? actorsAfter : []).find((row) => row.id === input.id) ?? updated;
      }
      if (input.capabilities !== undefined) writePartnerCapabilities(updated.id, input.capabilities);
      return { ok: true, partner: partnerRow(updated) };
    }
    if (action === 'companionImportSources') {
      const found = companionSource();
      return { ok: true, sources: found ? [found.source] : [] };
    }
    if (action === 'companionImportPreview') {
      const found = companionSource();
      if (!found) return { ok: false, errorCode: 'IMPORT_UNAVAILABLE' };
      const entryId = 'bot:' + found.externalId;
      return { ok: true, preview: {
        id: 'preview:' + found.externalId,
        source: found.source,
        name: found.manifest.name,
        ...(found.manifest.avatarBase64 ? { avatarImageBase64: found.manifest.avatarBase64 } : {}),
        entries: [{ id: entryId, category: 'bots', name: found.manifest.name,
          description: found.manifest.description || '', selected: true, enabled: true }],
      } };
    }
    if (action === 'companionImportStart') {
      const found = companionSource();
      if (!found) return { ok: false, errorCode: 'IMPORT_UNAVAILABLE' };
      const [input] = args;
      const requestId = String(input?.requestId || crypto.randomUUID());
      const existing = companionImportResults.get(requestId);
      if (existing) return { ok: true, result: existing };
      const before = (await request('/v1/actors')).find((row) => row.kind === 'bot'
        && row.externalId === found.externalId);
      const actor = await request('/v1/actors', 'POST', {
        kind: 'bot', externalId: found.externalId,
        name: String(input?.name || found.manifest.name),
        operationId: 'import-partner:' + found.externalId,
      });
      if (found.manifest.avatarBase64) {
        await request('/v1/actors/' + actor.id + '/profile', 'POST', {
          name: String(input?.name || found.manifest.name),
          avatar: dataAvatar(found.manifest.avatarBase64), avatarSource: null,
        });
      }
      const entryId = 'bot:' + found.externalId;
      const result = { requestId, botId: actor.id, status: 'complete', saved: true,
        duplicate: Boolean(before), checks: [{ entryId, status: 'verified' }], savedEntryIds: [entryId] };
      companionImportResults.set(requestId, result);
      return { ok: true, result };
    }
    if (action === 'companionImportStatus') {
      const [requestId] = args;
      return { ok: true, result: companionImportResults.get(String(requestId)) || null };
    }
    if (action === 'status') {
      // A paired browser reaches this only after the Host verified the account against the
      // server; the group routes themselves answer the connected check.
      return { enabled: true, connected: true, personalMask: true };
    }
    if (action === 'manage') {
      const [input] = args;
      const groupId = input?.groupId;
      const operationId = input?.operationId || crypto.randomUUID();
      const type = input?.action?.type;
      if (!idPattern.test(String(groupId ?? '')) || typeof type !== 'string') {
        return { ok: false, errorCode: 'INVALID_PARAMS' };
      }
      if (type === 'read') {
        // The renderer names a message; the read cursor is a sequence.
        const target = await request(roomPath(groupId) + '/messages/' + input.action.messageId);
        const posted = await request(roomPath(groupId) + '/read', 'POST', {
          operationId, readSeq: Number(target.seq), threadRootId: null,
        });
        return { ok: true, ...posted };
      }
      if (type === 'notifications') {
        return {
          ok: true,
          ...(await request(roomPath(groupId) + '/read', 'POST', {
            operationId, readSeq: 0, notificationMode: input.action.mode,
          })),
        };
      }
      if (type === 'update') {
        const patch = { operationId };
        for (const key of [
          'name', 'topic', 'description', 'expectedRevision', 'responseMode',
          'speakingMode', 'allowMemberInvites', 'assistant',
        ]) {
          if (input.action[key] !== undefined) patch[key] = input.action[key];
        }
        return { ok: true, ...(await request(roomPath(groupId), 'PATCH', patch)) };
      }
      if (type === 'nickname') {
        await request(roomPath(groupId) + '/nickname', 'POST', {
          operationId, actorId: input.action.actorId, nickname: input.action.nickname,
        });
        return { ok: true };
      }
      if (type === 'member') {
        const body = { operationId, actorId: input.action.actorId, action: input.action.action };
        if (input.action.role !== undefined) body.role = input.action.role;
        await request(roomPath(groupId) + '/members', 'POST', body);
        return { ok: true };
      }
      if (type === 'transfer') {
        await request(roomPath(groupId) + '/transfer', 'POST', {
          operationId, actorId: input.action.actorId,
        });
        return { ok: true };
      }
      if (type === 'botAccess') {
        await request(roomPath(groupId) + '/bot-access', 'POST', {
          operationId,
          actorId: input.action.actorId,
          access: input.action.access,
          expectedRevision: input.action.expectedRevision,
        });
        return { ok: true };
      }
      if (type === 'dissolve') {
        return {
          ok: true,
          ...(await request(roomPath(groupId) + '/dissolve', 'POST', {
            operationId, expectedRevision: input.action.expectedRevision,
          })),
        };
      }
      if (type === 'archive') {
        return {
          ok: true,
          ...(await request(roomPath(groupId), 'PATCH', {
            operationId, expectedRevision: input.action.expectedRevision, archived: input.action.archived,
          })),
        };
      }
      if (type === 'assistantDevice') {
        return {
          ok: true,
          ...(await request(roomPath(groupId) + '/assistant-device', 'POST', {
            operationId, deviceId: input.action.deviceId,
          })),
        };
      }
      // avatar / hide / retryAttachment / cancelAssistantDeviceWait are not served by this
      // server version; refuse with a stable code instead of pretending the write happened.
      return { ok: false, errorCode: 'UNSUPPORTED_CAPABILITY' };
    }
    if (action === 'planCreate') {
      // The Desktop planner normally opens the arrangement from a held request; the Web
      // preview has no planner yet, so the same documented route is exposed for a caller
      // that already decided the steps.
      const [input] = args;
      const posted = await request(roomPath(input.groupId) + '/plans', 'POST', {
        operationId: input.operationId || crypto.randomUUID(),
        sourceMessageId: input.sourceMessageId,
        organizerId: input.organizerId,
        request: input.request,
        steps: input.steps,
      });
      return { ok: true, plan: posted };
    }
    if (action === 'planAction') {
      const [input] = args;
      // The Desktop renderer's plan input carries no revision; the server requires the
      // revision the caller saw, so read the plan first (one round trip, same transaction).
      let revision = input.expectedRevision;
      if (!Number.isInteger(revision)) {
        const rows = await request(roomPath(input.groupId) + '/plans?ids=' + encodeURIComponent(input.planId));
        revision = Array.isArray(rows) ? rows[0]?.revision : undefined;
      }
      const body = {
        operationId: input.operationId || crypto.randomUUID(),
        action: input.action,
        expectedRevision: revision,
      };
      if (input.position !== undefined) body.position = input.position;
      if (input.botId !== undefined) body.botId = input.botId;
      if (input.executionId !== undefined) body.executionId = input.executionId;
      return { ok: true, plan: await request(roomPath(input.groupId) + '/plans/' + input.planId, 'POST', body) };
    }
    if (action === 'planComment') {
      const [input] = args;
      const posted = await request(roomPath(input.groupId) + '/plans/' + input.planId + '/messages', 'POST', {
        operationId: input.operationId || crypto.randomUUID(),
        content: [{ type: 'text', text: input.text }],
      });
      return { ok: true, messageId: posted.id };
    }
    if (action === 'executionControl') {
      const [input] = args;
      const posted = await request(
        roomPath(input.groupId) + '/executions/' + input.executionId + '/control'
          + (input.runEpoch === undefined ? '' : '?runEpoch=' + encodeURIComponent(input.runEpoch)),
        'POST',
        { operationId: input.operationId || crypto.randomUUID(), action: input.action },
      );
      return { ok: true, ...posted };
    }
    if (action === 'mask') {
      const [input] = args;
      if (input?.action) {
        return {
          ok: true,
          state: await request(roomPath(input.groupId) + '/mask', 'POST', {
            ...input.action,
            operationId: input.operationId || crypto.randomUUID(),
          }),
        };
      }
      return { ok: true, state: await request(roomPath(input.groupId) + '/mask') };
    }
    if (action === 'mentions') {
      const [input] = args;
      if (input?.history) {
        const query = new URLSearchParams({ limit: '50' });
        if (input.before) query.set('before', input.before);
        const page = await request(roomPath(input.groupId) + '/mentions?' + query);
        return { ok: true, mentions: page.mentions || [], hasMore: page.hasMore === true, ...(page.original ? { original: page.original } : {}) };
      }
      const posted = await request(roomPath(input.groupId) + '/mentions/read', 'POST', {
        operationId: input.operationId || crypto.randomUUID(),
        readIds: input.readIds || [],
      });
      return { ok: true, ...posted };
    }
    if (action === 'reactors') {
      const [input] = args;
      const rows = await request(
        roomPath(input.groupId) + '/messages/' + input.messageId + '/reactions?emoji=' + encodeURIComponent(input.emoji),
      );
      return { ok: true, reactors: Array.isArray(rows) ? rows : [] };
    }
    if (action === 'react') {
      const [input] = args;
      await request(roomPath(input.groupId) + '/messages/' + input.messageId + '/reactions', 'POST', {
        operationId: input.operationId || crypto.randomUUID(),
        emoji: input.emoji,
        present: input.present,
      });
      return { ok: true };
    }
    if (action === 'thread') {
      const [input] = args;
      const query = new URLSearchParams({ limit: String(input.limit ?? 50), threadRootId: input.rootId });
      if (input.before !== undefined) query.set('before', String(input.before));
      const snap = await request(roomPath(input.groupId) + '/snapshot');
      const replies = await request(roomPath(input.groupId) + '/messages?' + query);
      const media = await loadMedia(request, input.groupId, [...replies, ...(snap.messages || [])]);
      const readRow = Array.isArray(snap.reads)
        ? snap.reads.find((row) => row.thread_key === input.rootId) : undefined;
      // The reader's position before this open drives the blue NEW divider; keep it
      // even though opening the thread advances the stored cursor below.
      const readBefore = Number(readRow?.read_seq ?? 0);
      const following = readRow?.following === true;
      if (input.markRead === true && replies.length) {
        const latest = replies.reduce((max, reply) => Number(reply.seq) > Number(max?.seq || 0) ? reply : max, replies[0]);
        await request(roomPath(input.groupId) + '/read', 'POST', {
          operationId: input.operationId || crypto.randomUUID(),
          readSeq: Number(latest.seq), threadRootId: input.rootId,
        });
      }
      const projected = replies.map((m) => message(m, self, snap.members || [], input.groupId, media));
      const root = (snap.messages || [])
        .map((m) => message(m, self, snap.members || [], input.groupId, media))
        .find((m) => m.id === input.rootId);
      return { ok: true, root, replies: projected, hasMore: replies.length >= (input.limit ?? 50), readBefore, following };
    }
    if (action === 'followThread') {
      const [input] = args;
      const posted = await request(roomPath(input.groupId) + '/read', 'POST', {
        operationId: input.operationId || crypto.randomUUID(),
        readSeq: 0,
        threadRootId: input.rootId,
        following: input.following,
      });
      return { ok: true, following: posted.following === true };
    }
    if (action === 'refreshProfile') {
      await request('/v1/profile/refresh', 'POST', {});
      return { ok: true };
    }
    throw Object.assign(new Error('UNSUPPORTED_ACTION'), { code: 'UNSUPPORTED_CAPABILITY' });
  } catch (error) {
    return failure(error);
  }
}
