/** Text-only view of the self-hosted chat API, in the upstream Desktop group's presentation shape. */
const idPattern =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const roomPath = (id) => {
  if (!idPattern.test(id)) throw new Error('INVALID_GROUP_ID');
  return '/v1/conversations/' + id;
};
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
    isSelf: m.id === self,
    isOwned: m.ownerActorId === self,
  };
}
function message(m, self) {
  return {
    id: m.id,
    sequence: Number(m.seq),
    serverSequence: String(m.seq),
    kind: 'message',
    authorKind: m.author?.kind === 'bot' ? 'bot' : 'user',
    authorName: m.author?.name || '',
    authorBotId: m.authorId,
    isSelf: m.authorId === self,
    content: (m.content || [])
      .filter((b) => b.type === 'text')
      .map((b) => b.text)
      .join('\n'),
    mentions: { all: false, botIds: m.mentions || [] },
    noticeCode: null,
    planId: null,
    files: [],
    attachments: [],
    createdAt: Date.parse(m.createdAt),
    threadRootId: m.threadRootId,
    replyCount: m.replyCount || 0,
  };
}
function project(snapshot, latest, self, limit) {
  const room = snapshot.room;
  const rows = latest
    .map((m) => message(m, self))
    .sort((a, b) => a.sequence - b.sequence);
  const last = rows.at(-1);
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
    members: snapshot.members.map((m) => member(m, self)),
    speakingBotIds: [],
    planningBotId: null,
    openPlan: null,
    lastMessage: last
      ? {
          messageId: last.id,
          authorKind: last.authorKind,
          authorName: last.authorName,
          preview: last.content,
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
    readSequence:
      snapshot.reads?.find((r) => r.thread_key === 'main')?.read_seq || '0',
    round: { status: 'idle', speakers: [], canStop: false, canContinue: false },
    plans: [],
  };
}
export async function groupAction(action, args, account, request) {
  const limit = 100;
  if (action === 'groups') {
    const all = [];
    let after = '';
    do {
      const page = await request(
        '/v1/conversations?limit=100&after=' + encodeURIComponent(after),
      );
      for (const room of page) {
        const snap = await request(roomPath(room.id) + '/snapshot');
        all.push(project(snap, snap.messages, account.id, limit));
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
    return { ok: true, group: project(snap, rows, account.id, limit) };
  }
  if (action === 'send') {
    const [input] = args;
    if (
      !input ||
      typeof input.text !== 'string' ||
      !input.text.trim() ||
      !input.clientId ||
      !Array.isArray(input.mentions?.botIds) ||
      input.mentions.all ||
      input.mentions.allBots ||
      input.attachments?.length ||
      input.division ||
      input.quote
    )
      return { ok: false, errorCode: 'UNSUPPORTED_CAPABILITY' };
    const posted = await request(
      roomPath(input.groupId) + '/messages',
      'POST',
      {
        operationId: input.clientId,
        content: [{ type: 'text', text: input.text }],
        mentions: input.mentions.botIds,
      },
    );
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
  throw new Error('UNSUPPORTED_ACTION');
}
