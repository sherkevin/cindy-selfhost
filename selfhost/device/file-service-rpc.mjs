/**
 * Compatibility bridge between the pinned v0.1.150 remote-file-service
 * NDJSON protocol and the existing Device Link relay.
 *
 * The upstream public client (`FileServiceClient`) expects a byte stream:
 * write NDJSON frames to the daemon stdin and receive daemon stdout.  This
 * module supplies that stream over two opaque Device Link push channels and,
 * on the target, runs the pinned `runFileService` daemon in memory.
 *
 * The bridge deliberately keeps the preview's existing limits: one fixed
 * workdir per target, a read-only method allowlist, configured chunk and
 * cumulative byte caps, preview truncation, and no events/search/watch/write.
 * It does not add a relay or relax the scoped writer used by the custom
 * fs-transfer path.
 */
import { createHash, randomUUID } from 'node:crypto';
import { PassThrough } from 'node:stream';
import { FileServiceClient } from '@cindy/remote-file-service/client';
import {
  FILE_SERVICE_SCHEMA_VERSION,
  NdjsonLineDecoder,
  encodeNdjsonFrame,
  runFileService,
} from '@cindy/remote-file-service';
import { FileServiceError, safeReceiveFile, truncateUtf8 } from './file-service.mjs';

export const FS_RPC_CTL = 'aindy.fs.rpc.ctl.v1';
export const FS_RPC_OUT = 'aindy.fs.rpc.out.v1';
export const FS_RPC_WORKDIR_SENTINEL = '@target-workdir';
const ALLOWED_METHODS = new Set(['handshake', 'listDir', 'readFile', 'readFileChunk', 'stat']);
const MAX_RPC_LINE_BYTES = 1024 * 1024;
const MAX_SESSIONS = 8;
const MAX_LIST_ENTRIES = 500;
const silent = { debug() {}, info() {}, warn() {}, error() {} };
const sha256Hex = (bytes) => createHash('sha256').update(bytes).digest('hex');

function sendErrorFrame(session, id, code, message) {
  session.sendFrame({ id, ok: false, error: { code, message } });
}

function isObject(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

/**
 * Target side: one in-memory original daemon per controller session.  The peer
 * supplies NDJSON frames but not a workdir; every request is rewritten to the
 * target's fixed workdir before it reaches the pinned daemon.
 */
export class InboundFileServiceRpc {
  constructor(config, sendPush, options = {}) {
    this.config = config;
    this.sendPush = sendPush;
    this.sessions = new Map();
    this.idleMs = Number.isSafeInteger(options.idleMs) && options.idleMs > 0 ? options.idleMs : 60_000;
    this.onSessionClosed = typeof options.onSessionClosed === 'function' ? options.onSessionClosed : null;
    this.onSessionOpened = typeof options.onSessionOpened === 'function' ? options.onSessionOpened : null;
  }

  touch(session) {
    if (session.timer) clearTimeout(session.timer);
    session.lastActivity = Date.now();
    session.timer = setTimeout(() => this.closeSession(session, 'IDLE_TIMEOUT'), this.idleMs);
    session.timer.unref?.();
  }

  handlePush(message) {
    const payload = message.payload;
    if (!isObject(payload) || payload.channel !== FS_RPC_CTL) return false;
    const sessionId = payload.session;
    if (typeof sessionId !== 'string' || !/^[A-Za-z0-9_-]{1,64}$/.test(sessionId)) return true;
    const source = typeof message.src === 'string' ? message.src : null;
    if (!source) return true;
    if (payload.kind === 'open') {
      this.open(sessionId, source);
      return true;
    }
    const session = this.sessions.get(sessionId);
    if (!session || session.source !== source) return true;
    if (payload.kind === 'data') {
      if (typeof payload.dataBase64 !== 'string') return true;
      const bytes = Buffer.from(payload.dataBase64, 'base64');
      if (bytes.length > MAX_RPC_LINE_BYTES) {
        this.closeSession(session, 'REQUEST_TOO_LARGE');
        return true;
      }
      this.touch(session);
      const frames = session.inputDecoder.push(bytes);
      for (const frame of frames) this.handleRequest(session, frame);
      return true;
    }
    if (payload.kind === 'close') this.closeSession(session, 'CONTROLLER_CLOSED');
    return true;
  }

  open(sessionId, source) {
    if (this.sessions.has(sessionId)) return;
    if (this.sessions.size >= MAX_SESSIONS) {
      this.sendPush(source, {
        channel: FS_RPC_OUT,
        session: sessionId,
        kind: 'error',
        code: 'TOO_MANY_FILE_SESSIONS',
        message: 'too many concurrent file RPC sessions',
      });
      return;
    }
    const input = new PassThrough();
    const output = new PassThrough();
    const session = {
      id: sessionId,
      source,
      lastActivity: Date.now(),
      timer: null,
      input,
      inputDecoder: new NdjsonLineDecoder({ onCorruptLine: () => undefined }),
      outputDecoder: new NdjsonLineDecoder({ onCorruptLine: () => undefined }),
      requests: new Map(),
      requestedBytes: 0,
      receivedBytes: 0,
      closed: false,
      done: runFileService(input, output, { logger: silent }),
      sendFrame: (frame) => {
        if (session.closed) return;
        this.sendPush(source, {
          channel: FS_RPC_OUT,
          session: sessionId,
          kind: 'data',
          dataBase64: Buffer.from(encodeNdjsonFrame(frame)).toString('base64'),
        });
      },
    };
    output.on('data', (chunk) => {
      for (const frame of session.outputDecoder.push(chunk)) this.handleResponse(session, frame);
    });
    output.on('error', () => this.closeSession(session, 'DAEMON_ERROR'));
    this.sessions.set(sessionId, session);
    this.touch(session);
    this.sendPush(source, { channel: FS_RPC_OUT, session: sessionId, kind: 'ready' });
    this.onSessionOpened?.(sessionId, source);
  }

  handleRequest(session, frame) {
    if (!isObject(frame) || !Number.isSafeInteger(frame.id) || typeof frame.method !== 'string') {
      return;
    }
    const id = frame.id;
    if (!ALLOWED_METHODS.has(frame.method)) {
      sendErrorFrame(session, id, 'UNKNOWN_METHOD', `method ${frame.method} is not enabled for device preview files`);
      return;
    }
    if (frame.params !== undefined && !isObject(frame.params)) {
      sendErrorFrame(session, id, 'BAD_REQUEST', 'params must be an object');
      return;
    }
    const params = { ...(frame.params ?? {}) };
    if (frame.method !== 'handshake') params.workdir = this.config.workdir;
    if (frame.method === 'listDir') {
      const requested = Number.isSafeInteger(params.maxEntries) ? params.maxEntries : MAX_LIST_ENTRIES;
      params.maxEntries = Math.min(requested, MAX_LIST_ENTRIES);
    }
    if (frame.method === 'readFileChunk') {
      const { offset, length } = params;
      if (!Number.isSafeInteger(offset) || offset < 0 || !Number.isSafeInteger(length) || length < 1) {
        sendErrorFrame(session, id, 'BAD_REQUEST', 'offset/length must be positive integers');
        return;
      }
      if (length > this.config.chunkBytes) {
        sendErrorFrame(session, id, 'BAD_REQUEST', `chunk length exceeds ${this.config.chunkBytes}`);
        return;
      }
      if (offset + length > this.config.maxTransferBytes) {
        sendErrorFrame(session, id, 'OPERATION_FAILED', 'chunk exceeds the configured transfer cap');
        return;
      }
      if (session.requestedBytes + length > this.config.maxTransferBytes) {
        sendErrorFrame(session, id, 'OPERATION_FAILED', 'cumulative reads exceed the configured transfer cap');
        return;
      }
      session.requestedBytes += length;
      session.requests.set(id, { method: frame.method, length });
    } else {
      session.requests.set(id, { method: frame.method, length: null });
    }
    session.input.write(encodeNdjsonFrame({ id, method: frame.method, params }));
  }

  handleResponse(session, frame) {
    if (!isObject(frame) || !Number.isSafeInteger(frame.id)) return;
    const request = session.requests.get(frame.id);
    if (!request) return;
    session.requests.delete(frame.id);
    this.touch(session);
    let outbound = frame;
    if (frame.ok && request.method === 'readFile' && isObject(frame.result) && typeof frame.result.content === 'string') {
      const cut = truncateUtf8(frame.result.content, this.config.maxPreviewBytes);
      if (cut.truncated) {
        outbound = {
          ...frame,
          result: {
            ...frame.result,
            content: cut.content,
            truncated: true,
          },
        };
      }
    }
    if (frame.ok && request.method === 'readFileChunk' && isObject(frame.result)) {
      const data = typeof frame.result.dataBase64 === 'string' ? Buffer.from(frame.result.dataBase64, 'base64') : null;
      if (!Number.isSafeInteger(frame.result.size) || frame.result.size < 0) {
        outbound = { id: frame.id, ok: false, error: { code: 'OPERATION_FAILED', message: 'daemon returned an invalid file size' } };
      } else if (frame.result.size > this.config.maxTransferBytes) {
        outbound = { id: frame.id, ok: false, error: { code: 'OPERATION_FAILED', message: 'file size exceeds the configured transfer cap' } };
      } else if (!data || data.length > request.length || data.length > this.config.chunkBytes) {
        outbound = { id: frame.id, ok: false, error: { code: 'OPERATION_FAILED', message: 'daemon returned an out-of-range chunk' } };
      } else {
        session.receivedBytes += data.length;
        if (session.receivedBytes > this.config.maxTransferBytes) {
          outbound = { id: frame.id, ok: false, error: { code: 'OPERATION_FAILED', message: 'cumulative bytes exceed the configured transfer cap' } };
        }
      }
    }
    session.sendFrame(outbound);
  }

  closeSession(session, reason) {
    if (!session || session.closed) return;
    session.closed = true;
    if (session.timer) clearTimeout(session.timer);
    session.timer = null;
    this.sessions.delete(session.id);
    session.input.end();
    void session.done.catch(() => undefined);
    session.sendFrame = () => undefined;
    this.sendPush(session.source, {
      channel: FS_RPC_OUT,
      session: session.id,
      kind: 'closed',
      reason,
    });
    this.onSessionClosed?.(session.id, reason, session.source);
  }

  closeSessionsForSource(source, reason = 'PEER_OFFLINE') {
    for (const session of [...this.sessions.values()]) {
      if (session.source === source) this.closeSession(session, reason);
    }
  }

  closeAll() {
    for (const session of [...this.sessions.values()]) this.closeSession(session, 'TARGET_CLOSED');
  }
}

/**
 * Controller side: a `FileServiceStream` for the pinned public client.  Writes
 * become Device Link pushes; daemon output arrives as pushes and is delivered to
 * the client's stdout callbacks.  Closing the relay marks pending client calls
 * with a transport error.
 */
export class RelayFileServiceStream {
  constructor({ sendPush, to, sessionId = `rpc-${randomUUID()}`, timeoutMs = 20_000 }) {
    this.sendPush = sendPush;
    this.to = to;
    this.sessionId = sessionId;
    this.timeoutMs = timeoutMs;
    this.stdout = new Set();
    this.stdoutText = new Set();
    this.stderr = new Set();
    this.close = new Set();
    this.error = new Set();
    this.dead = false;
    this.closeInfo = null;
    this.failure = null;
    if (!this.sendPush(this.to, { channel: FS_RPC_CTL, session: this.sessionId, kind: 'open' }, this)) {
      setTimeout(() => this.remoteError(new FileServiceError('NOT_CONNECTED', 'device link is not connected')), 0);
    }
  }

  write(data) {
    if (this.dead) return;
    const bytes = Buffer.isBuffer(data) ? data : Buffer.from(String(data), 'utf8');
    if (!this.sendPush(this.to, {
      channel: FS_RPC_CTL,
      session: this.sessionId,
      kind: 'data',
      dataBase64: bytes.toString('base64'),
    }, this)) {
      this.remoteError(new FileServiceError('NOT_CONNECTED', 'device link is not connected'));
    }
  }

  onStdout(cb) {
    this.stdoutText.add(cb);
    return () => this.stdoutText.delete(cb);
  }

  onStdoutBytes(cb) {
    this.stdout.add(cb);
    return () => this.stdout.delete(cb);
  }

  onStderr(cb) {
    this.stderr.add(cb);
    return () => this.stderr.delete(cb);
  }

  onClose(cb) {
    if (this.dead && this.closeInfo) {
      cb(this.closeInfo);
      return () => undefined;
    }
    this.close.add(cb);
    return () => this.close.delete(cb);
  }

  onError(cb) {
    this.error.add(cb);
    return () => this.error.delete(cb);
  }

  kill() {
    if (this.dead) return;
    this.sendPush(this.to, { channel: FS_RPC_CTL, session: this.sessionId, kind: 'close' }, this);
    this.remoteClose({ code: 0, signal: 'SIGTERM', reason: 'DISPOSED' });
  }

  receive(bytes) {
    if (this.dead) return;
    const buffer = Buffer.from(bytes);
    for (const cb of this.stdout) cb(buffer);
    if (this.stdoutText.size) {
      const text = buffer.toString('utf8');
      for (const cb of this.stdoutText) cb(text);
    }
  }

  remoteError(error) {
    if (this.dead) return;
    this.dead = true;
    this.failure = {
      code: error?.code ?? 'CHANNEL_ERROR',
      message: error instanceof Error ? error.message : String(error),
    };
    for (const cb of this.error) cb(error instanceof Error ? error : new Error(String(error)));
    this.error.clear();
    this.remoteClose({ code: 1006, signal: null, reason: 'CHANNEL_ERROR' });
  }

  remoteClose(info = { code: 1006, signal: null }) {
    if (this.dead && this.closeInfo && this.closeInfo !== info) return;
    this.dead = true;
    this.closeInfo = info;
    for (const cb of this.close) cb(info);
    this.close.clear();
  }
}

/**
 * Run a sequence of original `FileServiceClient.request` calls through one
 * Device Link stream.  Each call result or error is reported, so negative
 * cases (binary preview, traversal, disabled write) can be asserted without
 * aborting the session.
 */
export async function callOriginalFileService({ sendPush, to, calls, onStream }) {
  const stream = new RelayFileServiceStream({ sendPush, to });
  onStream?.(stream);
  const client = new FileServiceClient({ stream, requestTimeoutMs: 20_000 });
  const results = [];
  try {
    const handshake = await client.connect();
    results.push({ method: 'handshake', ok: true, result: handshake });
    for (const call of calls) {
      try {
        const result = await client.request(call.method, call.params ?? {});
        results.push({ method: call.method, ok: true, result });
      } catch (error) {
        results.push({
          method: call.method,
          ok: false,
          code: error?.code ?? 'FAILED',
          message: error instanceof Error ? error.message : String(error),
        });
      }
    }
    return { stream, client, results };
  } catch (error) {
    results.push({
      method: 'connect',
      ok: false,
      code: error?.code ?? 'FAILED',
      message: error instanceof Error ? error.message : String(error),
    });
    return { stream, client, results };
  } finally {
    client.dispose();
  }
}

/**
 * Download a file using only the original public client calls (`stat` and
 * `readFileChunk`).  The original protocol has no whole-file SHA/manifest, so
 * the controller computes SHA-256 and verifies it against the caller's known
 * synthetic fixture when provided.  The existing safeReceiveFile boundary
 * writes the controller copy.
 */
export async function downloadOriginalFile({
  sendPush,
  to,
  relPath,
  dest,
  receiveDir,
  receiveRootReal,
  chunkBytes,
  maxTransferBytes,
  expectSha256,
  onStream,
}) {
  const stream = new RelayFileServiceStream({ sendPush, to });
  onStream?.(stream);
  const client = new FileServiceClient({ stream, requestTimeoutMs: 20_000 });
  try {
    await client.connect();
    const stat = await client.request('stat', { workdir: FS_RPC_WORKDIR_SENTINEL, relPath });
    if (stat.type !== 'file') throw new FileServiceError('NOT_A_FILE', 'path is not a file');
    if (!Number.isSafeInteger(stat.size) || stat.size < 0 || stat.size > maxTransferBytes) {
      throw new FileServiceError('FILE_TOO_LARGE', `file is ${stat.size} bytes, limit is ${maxTransferBytes}`);
    }
    if (!Number.isFinite(stat.mtimeMs)) throw new FileServiceError('BAD_RESPONSE', 'stat returned no mtime');
    const initial = { size: stat.size, mtimeMs: stat.mtimeMs };
    const hash = createHash('sha256');
    const parts = [];
    let offset = 0;
    let chunks = 0;
    while (offset < stat.size) {
      const length = Math.min(chunkBytes, stat.size - offset);
      const chunk = await client.request('readFileChunk', {
        workdir: FS_RPC_WORKDIR_SENTINEL,
        relPath,
        offset,
        length,
      });
      if (chunk.size !== initial.size || chunk.mtimeMs !== initial.mtimeMs) {
        throw new FileServiceError('SOURCE_CHANGED', 'source size or mtime changed during download; no destination was written');
      }
      const bytes = Buffer.from(chunk.dataBase64 ?? '', 'base64');
      if (bytes.length === 0 || bytes.length > length || offset + bytes.length > stat.size) {
        throw new FileServiceError('INTEGRITY_MISMATCH', 'daemon returned an out-of-range chunk');
      }
      hash.update(bytes);
      parts.push(bytes);
      offset += bytes.length;
      if (++chunks > 65536) throw new FileServiceError('INTEGRITY_MISMATCH', 'too many chunks');
    }
    if (offset !== stat.size) throw new FileServiceError('INTEGRITY_MISMATCH', 'download ended before declared size');
    const finalStat = await client.request('stat', { workdir: FS_RPC_WORKDIR_SENTINEL, relPath });
    if (finalStat.type !== 'file' || finalStat.size !== initial.size || finalStat.mtimeMs !== initial.mtimeMs) {
      throw new FileServiceError('SOURCE_CHANGED', 'source changed after the last chunk; no destination was written');
    }
    const sha256 = hash.digest('hex');
    if (expectSha256 && sha256 !== expectSha256) {
      throw new FileServiceError('INTEGRITY_MISMATCH', 'downloaded bytes do not match the expected SHA-256');
    }
    const written = await safeReceiveFile(
      receiveDir,
      dest || relPath.split('/').pop(),
      Buffer.concat(parts),
      { size: stat.size, sha256 },
      receiveRootReal,
    );
    return {
      size: stat.size,
      sha256,
      chunks,
      destination: written.destination,
      source: { size: initial.size, mtimeMs: initial.mtimeMs, metadataStableDuringRead: true, snapshotGuarantee: false },
      integrity: {
        mode: expectSha256 ? 'expected_sha256' : 'local_only',
        expectedSha256: expectSha256 ?? null,
        localSha256: sha256,
        localCopyVerified: true,
        caveat: expectSha256
          ? 'The expected digest was supplied by the operator; the original daemon has no source-signed manifest.'
          : 'Only received bytes and the local written copy were compared; the original daemon has no source-signed manifest.',
      },
    };
  } finally {
    client.dispose();
  }
}

export const FILE_SERVICE_SCHEMA = FILE_SERVICE_SCHEMA_VERSION;
