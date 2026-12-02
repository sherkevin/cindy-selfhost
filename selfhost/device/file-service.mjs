/**
 * Scoped file browsing/transfer over the existing Device Link relay.
 *
 * The data path deliberately reuses the pinned `@cindy/remote-file-service` daemon
 * (`runFileService`) and its NDJSON RPC protocol, which in turn uses
 * `@cindy/file-browser-core` for workdir containment, symlink realpath checks,
 * ignore rules and binary detection.  This module only:
 *
 *  - fixes one workdir per worker and never accepts a peer-supplied workdir;
 *  - exposes a four-operation allowlist (list, preview, open, chunk);
 *  - computes SHA-256 over the target-side bytes and checks it again after the
 *    controller writes its own synthetic destination file.
 *
 * It does not execute commands, write/delete on the target, or add a relay.
 */
import { createHash, randomBytes } from 'node:crypto';
import { constants as fsConstants } from 'node:fs';
import { lstat, mkdir, open, realpath, rename, rm } from 'node:fs/promises';
import path from 'node:path';
import { PassThrough } from 'node:stream';
import {
  FILE_SERVICE_SCHEMA_VERSION,
  NdjsonLineDecoder,
  encodeNdjsonFrame,
  runFileService,
} from '@cindy/remote-file-service';

export const FS_CHANNEL = 'aindy.fs.v1';
const DEFAULT_MAX_PREVIEW_BYTES = 64 * 1024;
const DEFAULT_MAX_TRANSFER_BYTES = 4 * 1024 * 1024;
const DEFAULT_CHUNK_BYTES = 64 * 1024;
const MAX_PATH_LENGTH = 4096;
const MAX_LIST_ENTRIES = 500;
const RPC_TIMEOUT_MS = 15_000;
const ALLOWED_OPS = new Set(['list', 'preview', 'open', 'chunk']);
const FD_PATH_ROOT = process.platform === 'linux' ? '/proc/self/fd' : null;
const SHA256_PATTERN = /^[0-9a-f]{64}$/;
const RECEIVE_TEMP_PREFIX = '.aindy-recv-';
const MAX_COMPONENT_LENGTH = 255;

const silent = { debug() {}, info() {}, warn() {}, error() {} };

export class FileServiceError extends Error {
  constructor(code, message) {
    super(message || code);
    this.name = 'FileServiceError';
    this.code = code;
  }
}

function sha256Hex(bytes) {
  return createHash('sha256').update(bytes).digest('hex');
}

function positiveInteger(value, fallback) {
  return Number.isSafeInteger(value) && value > 0 ? value : fallback;
}

/**
 * Create and canonicalize a receiveDir at an operator-controlled time.  The
 * returned canonical path is later compared with the descriptor opened at write
 * time, so path changes during receipt fail closed.  Never accepts the filesystem
 * root.
 */
export async function prepareReceiveRoot(receiveDir) {
  const input = path.resolve(receiveDir);
  await mkdir(input, { recursive: true, mode: 0o700 });
  const real = await realpath(input);
  if (real === path.parse(real).root) throw new FileServiceError('BAD_REQUEST', 'receiveDir may not be the filesystem root');
  return real;
}

/**
 * Truncate a UTF-8 string to at most maxBytes bytes without splitting a code
 * point.  The returned content always re-encodes to <= maxBytes bytes.
 */
export function truncateUtf8(content, maxBytes) {
  const bytes = Buffer.from(content, 'utf8');
  if (bytes.length <= maxBytes) return { content, truncated: false, bytes: bytes.length };
  let end = maxBytes;
  let lead = end - 1;
  while (lead >= 0 && (bytes[lead] & 0xc0) === 0x80) lead--;
  if (lead >= 0) {
    const byte = bytes[lead];
    const sequence = byte < 0x80 ? 1
      : (byte & 0xe0) === 0xc0 ? 2
      : (byte & 0xf0) === 0xe0 ? 3
      : (byte & 0xf8) === 0xf0 ? 4
      : 0;
    if (sequence === 0 || lead + sequence > end) end = lead;
  }
  const cut = bytes.subarray(0, end);
  return { content: cut.toString('utf8'), truncated: true, bytes: cut.length };
}

function fileServiceConfig(raw) {
  if (!raw || typeof raw !== 'object') return null;
  if (typeof raw.workdir !== 'string' || !path.isAbsolute(raw.workdir)) {
    throw new Error('fileService.workdir must be an absolute path');
  }
  const workdir = path.resolve(raw.workdir);
  const receiveDir = typeof raw.receiveDir === 'string' && raw.receiveDir
    ? path.resolve(raw.receiveDir)
    : path.join(workdir, 'received');
  return {
    workdir,
    receiveDir,
    maxPreviewBytes: positiveInteger(raw.maxPreviewBytes, DEFAULT_MAX_PREVIEW_BYTES),
    maxTransferBytes: positiveInteger(raw.maxTransferBytes, DEFAULT_MAX_TRANSFER_BYTES),
    chunkBytes: Math.min(positiveInteger(raw.chunkBytes, DEFAULT_CHUNK_BYTES), 1024 * 1024),
  };
}

/**
 * Target-side wrapper around the pinned file-service daemon.  One instance per worker;
 * every RPC carries the fixed workdir, so a peer path can only be workdir-relative.
 */
export class ScopedFileService {
  constructor(config) {
    this.config = fileServiceConfig(config);
    if (!this.config) throw new Error('fileService is not configured');
    this.input = new PassThrough();
    this.output = new PassThrough();
    this.pending = new Map();
    this.nextId = 1;
    this.closed = false;
    this.done = runFileService(this.input, this.output, { logger: silent });
    const decoder = new NdjsonLineDecoder({ onCorruptLine: () => undefined });
    this.output.on('data', (chunk) => {
      for (const frame of decoder.push(chunk)) {
        if (!frame || typeof frame.id !== 'number') continue;
        const entry = this.pending.get(frame.id);
        if (!entry) continue;
        this.pending.delete(frame.id);
        clearTimeout(entry.timer);
        if (frame.ok) entry.resolve(frame.result);
        else entry.reject(new FileServiceError(frame.error?.code ?? 'OPERATION_FAILED', frame.error?.message ?? 'file-service error'));
      }
    });
    this.output.on('error', (error) => this.failAll(error));
  }

  async start() {
    await mkdir(this.config.workdir, { recursive: true, mode: 0o700 });
    // Prepare receiveDir once at worker start, then pin its canonical path for
    // the lifetime of the worker.  Receipt never recursively creates paths.
    this.config.receiveRootReal = await prepareReceiveRoot(this.config.receiveDir);
    const info = await this.rpc('handshake', { clientSchemaVersion: FILE_SERVICE_SCHEMA_VERSION });
    if (info?.schemaVersion !== FILE_SERVICE_SCHEMA_VERSION) {
      throw new Error(`file-service schema ${info?.schemaVersion} does not match ${FILE_SERVICE_SCHEMA_VERSION}`);
    }
    return info;
  }

  rpc(method, params) {
    if (this.closed) return Promise.reject(new FileServiceError('CHANNEL_CLOSED', 'file service is closed'));
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new FileServiceError('TIMEOUT', `${method} timed out`));
      }, RPC_TIMEOUT_MS);
      timer.unref?.();
      this.pending.set(id, { resolve, reject, timer });
      this.input.write(encodeNdjsonFrame({ id, method, params }));
    });
  }

  async hashFile(relPath, expectedSize) {
    const hash = createHash('sha256');
    let offset = 0;
    let total = 0;
    let guard = 0;
    do {
      const chunk = await this.rpc('readFileChunk', {
        workdir: this.config.workdir,
        relPath,
        offset,
        length: this.config.chunkBytes,
      });
      const bytes = Buffer.from(chunk.dataBase64 ?? '', 'base64');
      total += bytes.length;
      if (total > this.config.maxTransferBytes) throw new FileServiceError('FILE_TOO_LARGE', 'file exceeds transfer limit');
      hash.update(bytes);
      offset += bytes.length;
      if (chunk.eof) break;
      if (bytes.length === 0 || ++guard > 65536) throw new FileServiceError('OPERATION_FAILED', 'file did not advance');
    } while (offset < expectedSize || (expectedSize === 0 && guard === 0));
    if (total !== expectedSize) throw new FileServiceError('INTEGRITY_MISMATCH', `expected ${expectedSize} bytes, read ${total}`);
    return { sha256: hash.digest('hex'), size: total };
  }

  async handle(op, params) {
    if (!ALLOWED_OPS.has(op)) throw new FileServiceError('UNSUPPORTED_OP', `unsupported file op ${String(op)}`);
    if (!params || typeof params !== 'object' || Array.isArray(params)) {
      throw new FileServiceError('BAD_REQUEST', 'params must be an object');
    }
    if (Object.hasOwn(params, 'workdir')) {
      throw new FileServiceError('BAD_REQUEST', 'workdir is fixed by the target worker');
    }
    const relPath = op === 'list' ? (params.path ?? '') : params.path;
    if (typeof relPath !== 'string' || relPath.length > MAX_PATH_LENGTH) {
      throw new FileServiceError('BAD_REQUEST', 'path must be a string');
    }
    if (op !== 'list' && relPath.length === 0) {
      throw new FileServiceError('BAD_REQUEST', 'path is required');
    }
    try {
      if (op === 'list') {
        const result = await this.rpc('listDir', {
          workdir: this.config.workdir,
          relPath,
          hideMetaFiles: true,
          maxEntries: MAX_LIST_ENTRIES,
        });
        return { entries: result.entries };
      }
      if (op === 'preview') {
        const result = await this.rpc('readFile', { workdir: this.config.workdir, relPath });
        const cut = truncateUtf8(result.content, this.config.maxPreviewBytes);
        return {
          relPath: result.relPath,
          content: cut.content,
          size: result.size,
          mtimeMs: result.mtimeMs,
          truncated: result.truncated || cut.truncated,
          sha256: sha256Hex(Buffer.from(cut.content, 'utf8')),
        };
      }
      if (op === 'open') {
        const stat = await this.rpc('stat', { workdir: this.config.workdir, relPath });
        if (stat.type !== 'file') throw new FileServiceError('NOT_A_FILE', 'path is not a file');
        if (stat.size > this.config.maxTransferBytes) {
          throw new FileServiceError('FILE_TOO_LARGE', `file is ${stat.size} bytes, limit is ${this.config.maxTransferBytes}`);
        }
        const hash = await this.hashFile(relPath, stat.size);
        return {
          relPath: stat.relPath,
          size: stat.size,
          mtimeMs: stat.mtimeMs,
          sha256: hash.sha256,
          chunkBytes: this.config.chunkBytes,
          maxTransferBytes: this.config.maxTransferBytes,
        };
      }
      const offset = params.offset;
      const length = params.length;
      if (!Number.isSafeInteger(offset) || offset < 0 || !Number.isSafeInteger(length) || length < 1) {
        throw new FileServiceError('BAD_REQUEST', 'offset/length must be positive integers');
      }
      if (length > this.config.chunkBytes) {
        throw new FileServiceError('BAD_REQUEST', `chunk length exceeds ${this.config.chunkBytes}`);
      }
      if (offset + length > this.config.maxTransferBytes) {
        throw new FileServiceError('FILE_TOO_LARGE', 'chunk range exceeds transfer limit');
      }
      const expectedSize = params.expectedSize;
      const expectedMtimeMs = params.expectedMtimeMs;
      if (expectedSize !== undefined && (!Number.isSafeInteger(expectedSize) || expectedSize < 0)) {
        throw new FileServiceError('BAD_REQUEST', 'expectedSize must be a non-negative integer');
      }
      if (expectedMtimeMs !== undefined && (!Number.isFinite(expectedMtimeMs) || expectedMtimeMs < 0)) {
        throw new FileServiceError('BAD_REQUEST', 'expectedMtimeMs must be an integer');
      }
      const result = await this.rpc('readFileChunk', {
        workdir: this.config.workdir,
        relPath,
        offset,
        length,
      });
      if (!Number.isSafeInteger(result.size) || result.size < 0 || result.size > this.config.maxTransferBytes) {
        throw new FileServiceError('FILE_TOO_LARGE', 'file exceeds transfer limit');
      }
      if (expectedSize !== undefined && result.size !== expectedSize) {
        throw new FileServiceError('METADATA_CHANGED', 'file size changed while reading');
      }
      if (expectedMtimeMs !== undefined && result.mtimeMs !== expectedMtimeMs) {
        throw new FileServiceError('METADATA_CHANGED', 'file mtime changed while reading');
      }
      const decoded = Buffer.from(result.dataBase64 ?? '', 'base64');
      if (decoded.length > length) throw new FileServiceError('BAD_RESPONSE', 'file service returned more bytes than requested');
      if (offset + decoded.length > result.size) {
        throw new FileServiceError('INTEGRITY_MISMATCH', 'chunk extends past the declared file size');
      }
      return { dataBase64: result.dataBase64, eof: result.eof, size: result.size, mtimeMs: result.mtimeMs };
    } catch (error) {
      if (error instanceof FileServiceError) throw error;
      const code = error && typeof error === 'object' && typeof error.code === 'string' ? error.code : 'OPERATION_FAILED';
      throw new FileServiceError(code, error instanceof Error ? error.message : String(error));
    }
  }

  failAll(error) {
    for (const [, entry] of this.pending) {
      clearTimeout(entry.timer);
      entry.reject(new FileServiceError('CHANNEL_ERROR', error instanceof Error ? error.message : 'file service channel error'));
    }
    this.pending.clear();
  }

  async close() {
    if (this.closed) return;
    this.closed = true;
    this.failAll(new Error('file service closed'));
    this.input.end();
    await this.done.catch(() => undefined);
    this.output.destroy();
  }
}

function destinationComponents(dest) {
  if (typeof dest !== 'string' || dest.length === 0 || dest.length > MAX_PATH_LENGTH) {
    throw new FileServiceError('BAD_REQUEST', 'destination must be a relative path');
  }
  if (dest.includes('\\') || dest.includes('\0')) {
    throw new FileServiceError('BAD_REQUEST', 'destination uses ambiguous path separators');
  }
  if (path.posix.isAbsolute(dest) || path.win32.isAbsolute(dest) || /^[a-zA-Z]:/.test(dest)) {
    throw new FileServiceError('BAD_REQUEST', 'destination must be relative');
  }
  const parts = dest.split('/');
  if (parts.some((part) => !part || part === '.' || part === '..' || part.length > MAX_COMPONENT_LENGTH)) {
    throw new FileServiceError('BAD_REQUEST', 'destination contains an unsafe path component');
  }
  return parts;
}

/** Lexical helper used by documentation/tests; the writer below is authoritative. */
export function resolveReceivePath(receiveDir, dest) {
  const parts = destinationComponents(dest);
  return path.join(path.resolve(receiveDir), ...parts);
}

function fdPath(fd) {
  if (!FD_PATH_ROOT) throw new FileServiceError('UNSAFE_PLATFORM', 'safe receive requires a Linux /proc/self/fd directory handle');
  return `${FD_PATH_ROOT}/${fd}`;
}

async function assertPinnedInsideRoot(fd, rootReal) {
  const real = await realpath(fdPath(fd));
  if (real !== rootReal && !real.startsWith(rootReal + path.sep)) {
    throw new FileServiceError('UNSAFE_DESTINATION', 'receive directory moved outside the approved root');
  }
}

async function lstatPinned(fd, name) {
  try {
    return await lstat(`${fdPath(fd)}/${name}`);
  } catch (error) {
    if (error?.code === 'ENOENT') return null;
    throw error;
  }
}

/**
 * Write one received file without following symlinks/reparse points out of
 * receiveDir.  Every parent is opened with O_DIRECTORY|O_NOFOLLOW and pinned by a
 * directory fd; the final name is written through that fd, a temporary file is
 * created with O_CREAT|O_EXCL|O_NOFOLLOW, and rename replaces the final entry.
 * The final file is reopened with O_NOFOLLOW and re-hashed.  Names are re-read
 * through the pinned descriptors at write time, so a pathname changed during
 * receipt cannot redirect the write.  Platforms without this facility fail closed.
 */
export async function safeReceiveFile(receiveDir, dest, bytes, expected, receiveRootReal) {
  if (!FD_PATH_ROOT || !fsConstants.O_NOFOLLOW || !fsConstants.O_DIRECTORY) {
    throw new FileServiceError('UNSAFE_PLATFORM', 'safe receive is unavailable on this platform');
  }
  if (!(bytes instanceof Uint8Array)) throw new FileServiceError('BAD_REQUEST', 'bytes must be a Uint8Array');
  if (!expected || !Number.isSafeInteger(expected.size) || expected.size !== bytes.length
    || typeof expected.sha256 !== 'string' || !SHA256_PATTERN.test(expected.sha256)
    || sha256Hex(bytes) !== expected.sha256) {
    throw new FileServiceError('INTEGRITY_MISMATCH', 'received bytes do not match the sender manifest');
  }
  if (typeof receiveRootReal !== 'string' || !receiveRootReal) {
    throw new FileServiceError('UNSAFE_PLATFORM', 'receiveDir was not prepared at worker start');
  }
  const parts = destinationComponents(dest);
  const rootInput = path.resolve(receiveDir);
  // Open the configured receiveDir itself with O_NOFOLLOW and derive the canonical
  // root from that descriptor.  Compare it to the path captured at worker start so
  // an ancestor renamed to a symlink before receipt fails closed.
  let rootHandle;
  try {
    rootHandle = await open(rootInput, fsConstants.O_RDONLY | fsConstants.O_DIRECTORY | fsConstants.O_NOFOLLOW);
  } catch (error) {
    if (error?.code === 'ENOENT') throw new FileServiceError('RECEIVE_DIR_MISSING', 'receiveDir does not exist');
    throw error;
  }
  const opened = [rootHandle];
  let current = rootHandle;
  let tempVia = null;
  try {
    const rootReal = await realpath(fdPath(rootHandle.fd));
    if (rootReal !== receiveRootReal) {
      throw new FileServiceError('RECEIVE_ROOT_CHANGED', 'receiveDir canonical path changed since worker start');
    }
    if (!(await rootHandle.stat()).isDirectory()) throw new FileServiceError('BAD_REQUEST', 'receiveDir is not a directory');
    if (rootReal === path.parse(rootReal).root) {
      throw new FileServiceError('BAD_REQUEST', 'receiveDir may not be the filesystem root');
    }
    await assertPinnedInsideRoot(rootHandle.fd, rootReal);
    for (const component of parts.slice(0, -1)) {
      const via = `${fdPath(current.fd)}/${component}`;
      try {
        await mkdir(via, { mode: 0o700 });
      } catch (error) {
        if (error?.code !== 'EEXIST') throw error;
      }
      let next;
      try {
        next = await open(via, fsConstants.O_RDONLY | fsConstants.O_DIRECTORY | fsConstants.O_NOFOLLOW);
      } catch {
        throw new FileServiceError('UNSAFE_DESTINATION', `destination parent is not a plain directory: ${component}`);
      }
      opened.push(next);
      current = next;
      await assertPinnedInsideRoot(current.fd, rootReal);
    }
    const name = parts.at(-1);
    const finalVia = `${fdPath(current.fd)}/${name}`;
    const existing = await lstatPinned(current.fd, name);
    if (existing?.isSymbolicLink()) throw new FileServiceError('DESTINATION_IS_SYMLINK', 'destination is a symbolic link');
    if (existing?.isDirectory()) throw new FileServiceError('DESTINATION_IS_DIRECTORY', 'destination is a directory');

    const tempName = `${RECEIVE_TEMP_PREFIX}${randomBytes(12).toString('hex')}.tmp`;
    tempVia = `${fdPath(current.fd)}/${tempName}`;
    let handle = null;
    try {
      handle = await open(tempVia, fsConstants.O_WRONLY | fsConstants.O_CREAT | fsConstants.O_EXCL | fsConstants.O_NOFOLLOW, 0o600);
      await handle.writeFile(bytes);
      await handle.sync();
      await handle.close();
      handle = null;

      await assertPinnedInsideRoot(current.fd, rootReal);
      const again = await lstatPinned(current.fd, name);
      if (again?.isSymbolicLink()) throw new FileServiceError('DESTINATION_IS_SYMLINK', 'destination became a symbolic link');
      if (again?.isDirectory()) throw new FileServiceError('DESTINATION_IS_DIRECTORY', 'destination became a directory');
      await rename(tempVia, finalVia);
      tempVia = null;

      const verify = await open(finalVia, fsConstants.O_RDONLY | fsConstants.O_NOFOLLOW);
      let written;
      try {
        written = await verify.readFile();
      } finally {
        await verify.close();
      }
      if (written.length !== expected.size || sha256Hex(written) !== expected.sha256) {
        throw new FileServiceError('INTEGRITY_MISMATCH', 'written file does not match the sender manifest');
      }
      const parentReal = await realpath(fdPath(current.fd));
      const absoluteDestination = path.join(parentReal, name);
      return {
        destination: path.relative(rootReal, absoluteDestination).split(path.sep).join('/'),
        absoluteDestination,
      };
    } finally {
      if (handle) await handle.close().catch(() => undefined);
    }
  } finally {
    if (tempVia) await rm(tempVia, { force: true }).catch(() => undefined);
    for (const handle of opened.reverse()) await handle.close().catch(() => undefined);
  }
}

/**
 * Controller side of a transfer.  `invoke` performs one Device Link invoke and
 * resolves with the target's scoped-file-service result.  The target computes the
 * SHA-256; the controller recomputes it over the received bytes and again after
 * writing its own copy.
 */
export async function transferRemote(invoke, config, relPath, dest) {
  if (!FD_PATH_ROOT || !fsConstants.O_NOFOLLOW || !fsConstants.O_DIRECTORY) {
    throw new FileServiceError('UNSAFE_PLATFORM', 'safe receive is unavailable on this platform');
  }
  if (typeof config.receiveRootReal !== 'string' || !config.receiveRootReal) {
    throw new FileServiceError('UNSAFE_PLATFORM', 'receiveDir was not prepared at worker start');
  }
  const meta = await invoke({ op: 'open', path: relPath });
  if (!meta || !Number.isSafeInteger(meta.size) || meta.size < 0
    || typeof meta.sha256 !== 'string' || !SHA256_PATTERN.test(meta.sha256)
    || !Number.isFinite(meta.mtimeMs) || meta.mtimeMs < 0) {
    throw new FileServiceError('BAD_RESPONSE', 'target returned an invalid sender manifest');
  }
  if (meta.size > config.maxTransferBytes) {
    throw new FileServiceError('FILE_TOO_LARGE', `file is ${meta.size} bytes, limit is ${config.maxTransferBytes}`);
  }
  if (meta.chunkBytes !== undefined && (!Number.isSafeInteger(meta.chunkBytes) || meta.chunkBytes < 1)) {
    throw new FileServiceError('BAD_RESPONSE', 'target returned an invalid chunk size');
  }
  const chunkBytes = Math.min(config.chunkBytes, meta.chunkBytes ?? config.chunkBytes);
  const hash = createHash('sha256');
  const parts = [];
  let offset = 0;
  let chunks = 0;
  while (offset < meta.size) {
    const length = Math.min(chunkBytes, meta.size - offset);
    const chunk = await invoke({
      op: 'chunk',
      path: relPath,
      offset,
      length,
      expectedSize: meta.size,
      expectedMtimeMs: meta.mtimeMs,
    });
    if (!chunk || typeof chunk.dataBase64 !== 'string' || !Number.isSafeInteger(chunk.size)
      || !Number.isFinite(chunk.mtimeMs)) {
      throw new FileServiceError('BAD_RESPONSE', 'target returned an invalid chunk');
    }
    if (chunk.size !== meta.size || chunk.mtimeMs !== meta.mtimeMs) {
      throw new FileServiceError('METADATA_CHANGED', 'file metadata changed during transfer');
    }
    const bytes = Buffer.from(chunk.dataBase64, 'base64');
    if (bytes.length === 0 || bytes.length > length) {
      throw new FileServiceError('BAD_RESPONSE', 'target returned an out-of-range chunk');
    }
    if (offset + bytes.length > meta.size || offset + bytes.length > config.maxTransferBytes) {
      throw new FileServiceError('INTEGRITY_MISMATCH', 'received bytes exceed the declared size');
    }
    hash.update(bytes);
    parts.push(bytes);
    offset += bytes.length;
    if (++chunks > 65536) throw new FileServiceError('BAD_RESPONSE', 'transfer has too many chunks');
  }
  if (offset !== meta.size) throw new FileServiceError('INTEGRITY_MISMATCH', `received ${offset} of ${meta.size} bytes`);
  const receivedSha = hash.digest('hex');
  if (receivedSha !== meta.sha256) throw new FileServiceError('INTEGRITY_MISMATCH', 'received bytes do not match target SHA-256');

  const bytes = Buffer.concat(parts);
  const written = await safeReceiveFile(
    config.receiveDir,
    dest || path.basename(relPath),
    bytes,
    { size: meta.size, sha256: receivedSha },
    config.receiveRootReal,
  );
  return {
    relPath,
    size: meta.size,
    mtimeMs: meta.mtimeMs,
    sha256: receivedSha,
    chunks,
    destination: written.destination,
    absoluteDestination: written.absoluteDestination,
  };
}

/** Read a controller file-service config without accepting a peer-supplied workdir. */
export function controllerFileConfig(raw) {
  return fileServiceConfig(raw);
}
