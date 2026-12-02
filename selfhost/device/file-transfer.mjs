/**
 * Resumable, cancellable, progress-visible read-only file transfer.
 *
 * One transfer is a journal plus a partial file under
 * <receiveDir>/.aindy-transfers/.  The journal records the exact confirmed byte
 * offset, source size/mtime, destination and expected digest.  A reader process
 * can be killed and restarted with the same transfer id; only the confirmed
 * prefix is reused.  If the source size/mtime no longer matches, the partial is
 * discarded and the transfer must restart from zero - old fragments are never
 * concatenated with a new source version.
 *
 * The destination is only created by the existing safeReceiveFile writer after
 * the complete part has been hashed and the source metadata checked again.
 */
import { createHash, randomUUID } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { access, lstat, mkdir, open, readFile, readdir, rename, unlink, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { FileServiceClient } from '@cindy/remote-file-service/client';
import { FileServiceError, resolveReceivePath, safeReceiveFile } from './file-service.mjs';
import { FS_RPC_WORKDIR_SENTINEL, RelayFileServiceStream } from './file-service-rpc.mjs';

export const TRANSFER_DIR_NAME = '.aindy-transfers';
const TRANSFER_ID = /^[A-Za-z0-9][A-Za-z0-9_-]{7,63}$/;
const SYNC_BATCH_BYTES = 512 * 1024;
const RECOVERABLE = new Set([
  'DEVICE_OFFLINE', 'CHANNEL_ERROR', 'CHANNEL_CLOSED', 'TIMEOUT', 'NOT_CONNECTED',
  'RELAY_UNAVAILABLE', 'TARGET_OFFLINE', 'OPERATION_FAILED',
]);
const sha256Hex = (bytes) => createHash('sha256').update(bytes).digest('hex');

export class TransferCancelled extends Error {
  constructor() {
    super('transfer cancelled by operator');
    this.name = 'TransferCancelled';
    this.code = 'CANCELLED';
  }
}

function transferDir(receiveDir) {
  return path.join(path.resolve(receiveDir), TRANSFER_DIR_NAME);
}

function journalPath(receiveDir, transferId) {
  return path.join(transferDir(receiveDir), `${transferId}.json`);
}

function partPath(receiveDir, transferId) {
  return path.join(transferDir(receiveDir), `${transferId}.part`);
}

function cancelPath(receiveDir, transferId) {
  return path.join(transferDir(receiveDir), `${transferId}.cancel`);
}

async function writeJsonAtomic(file, value, mode = 0o600) {
  const tmp = `${file}.${process.pid}.${randomUUID()}.tmp`;
  const text = JSON.stringify(value, null, 2) + '\n';
  let handle = null;
  try {
    handle = await open(tmp, 'w', mode);
    await handle.writeFile(text);
    await handle.sync();
    await handle.close();
    handle = null;
    await rename(tmp, file);
    const dir = await open(path.dirname(file), 'r');
    try { await dir.sync(); } catch { /* directory sync is not supported everywhere */ }
    await dir.close();
  } catch (error) {
    if (handle) await handle.close().catch(() => undefined);
    throw error;
  }
}

async function ensureTransferDir(receiveDir) {
  const dir = transferDir(receiveDir);
  await mkdir(dir, { recursive: true, mode: 0o700 });
  return dir;
}

async function readJournal(receiveDir, transferId) {
  try {
    return JSON.parse(await readFile(journalPath(receiveDir, transferId), 'utf8'));
  } catch (error) {
    if (error?.code === 'ENOENT') return null;
    throw error;
  }
}

async function writeJournal(receiveDir, journal) {
  await ensureTransferDir(receiveDir);
  journal.updatedAt = new Date().toISOString();
  await writeJsonAtomic(journalPath(receiveDir, journal.transferId), journal);
}

function progressSnapshot(journal, status = journal.status) {
  const total = journal.totalBytes ?? 0;
  const received = journal.receivedBytes ?? journal.confirmedBytes ?? 0;
  const confirmed = journal.confirmedBytes ?? 0;
  return {
    transferId: journal.transferId,
    status,
    controller: journal.controller,
    target: journal.target,
    path: journal.relPath,
    destination: journal.destination,
    transferDir: TRANSFER_DIR_NAME,
    receivedBytes: received,
    confirmedBytes: confirmed,
    totalBytes: total,
    percent: total > 0 ? Math.min(100, Math.round((received / total) * 1000) / 10) : status === 'completed' ? 100 : 0,
    source: journal.source ?? null,
    sourceSha256: journal.sourceSha256 ?? null,
    error: journal.error ?? null,
    updatedAt: new Date().toISOString(),
  };
}

async function writeProgressFile(progressFile, journal) {
  if (!progressFile) return;
  const target = path.resolve(progressFile);
  await mkdir(path.dirname(target), { recursive: true, mode: 0o700 });
  await writeJsonAtomic(target, progressSnapshot(journal), 0o600);
}

async function partSizeOf(receiveDir, transferId) {
  const info = await lstat(partPath(receiveDir, transferId)).catch(() => null);
  return info?.isFile() ? info.size : null;
}

function pidAlive(pid) {
  if (!Number.isSafeInteger(pid) || pid <= 0) return false;
  try {
    process.kill(pid, 0);
  } catch {
    return false;
  }
  // A killed reader can remain a zombie briefly after its launcher exits.
  try {
    const stat = readFileSync(`/proc/${pid}/stat`, 'utf8');
    const close = stat.lastIndexOf(')');
    return close >= 0 ? stat.slice(close + 2, close + 3) !== 'Z' : true;
  } catch {
    return true;
  }
}
function lockPath(receiveDir, transferId) {
  return path.join(transferDir(receiveDir), `${transferId}.lock`);
}

/**
 * One writer per transfer id.  A crashed process leaves its pid in the lock;
 * the next process may remove a stale lock and take over.  A live pid always
 * wins, so two recoveries cannot append to the same partial file.
 */
async function acquireTransferLock(receiveDir, transferId) {
  await ensureTransferDir(receiveDir);
  const file = lockPath(receiveDir, transferId);
  for (let attempt = 0; attempt < 3; attempt++) {
    try {
      const handle = await open(file, 'wx', 0o600);
      try {
        await handle.writeFile(`${process.pid}\n`);
        await handle.sync();
      } finally {
        await handle.close();
      }
      return async () => {
        await unlink(file).catch(() => undefined);
      };
    } catch (error) {
      if (error?.code !== 'EEXIST') throw error;
      const text = await readFile(file, 'utf8').catch(() => '');
      const pid = Number.parseInt(text.trim(), 10);
      if (Number.isSafeInteger(pid) && pidAlive(pid)) {
        throw new FileServiceError('TRANSFER_ACTIVE', 'another process is running this transfer');
      }
      if (!Number.isSafeInteger(pid)) {
        const info = await lstat(file).catch(() => null);
        if (info && Date.now() - info.mtimeMs < 2_000) {
          throw new FileServiceError('TRANSFER_ACTIVE', 'another process is acquiring this transfer');
        }
      }
      await unlink(file).catch(() => undefined);
    }
  }
  throw new FileServiceError('TRANSFER_ACTIVE', 'another process is running this transfer');
}


async function cancelled(receiveDir, transferId) {
  try {
    await access(cancelPath(receiveDir, transferId));
    return true;
  } catch {
    return false;
  }
}

async function requestSource(client, relPath) {
  const stat = await client.request('stat', { workdir: FS_RPC_WORKDIR_SENTINEL, relPath });
  if (stat.type !== 'file') throw new FileServiceError('NOT_A_FILE', 'path is not a file');
  if (!Number.isSafeInteger(stat.size) || stat.size < 0) throw new FileServiceError('BAD_RESPONSE', 'stat returned an invalid size');
  if (!Number.isFinite(stat.mtimeMs)) throw new FileServiceError('BAD_RESPONSE', 'stat returned an invalid mtime');
  return { size: stat.size, mtimeMs: stat.mtimeMs };
}

/**
 * Read the complete current source through the same pinned file service and
 * hash it.  The original daemon has no version token, so this content digest is
 * the version proof used before reusing a partial and again before committing a
 * destination.  Size/mtime checks still provide early abort.
 */
async function fingerprintWithClient(client, stat, relPath, chunkBytes, signalCancelled) {
  const hash = createHash('sha256');
  let offset = 0;
  let chunks = 0;
  while (offset < stat.size) {
    if (await signalCancelled?.()) throw new TransferCancelled();
    const length = Math.min(chunkBytes, stat.size - offset);
    const chunk = await client.request('readFileChunk', {
      workdir: FS_RPC_WORKDIR_SENTINEL,
      relPath,
      offset,
      length,
    });
    if (chunk.size !== stat.size || chunk.mtimeMs !== stat.mtimeMs) {
      throw new FileServiceError('SOURCE_CHANGED', 'source size or mtime changed while verifying its content');
    }
    const bytes = Buffer.from(chunk.dataBase64 ?? '', 'base64');
    if (bytes.length === 0 || bytes.length > length || offset + bytes.length > stat.size) {
      throw new FileServiceError('INTEGRITY_MISMATCH', 'daemon returned an out-of-range chunk while verifying source');
    }
    hash.update(bytes);
    offset += bytes.length;
    if (++chunks > 65536) throw new FileServiceError('INTEGRITY_MISMATCH', 'too many source chunks');
  }
  const finalStat = await client.request('stat', { workdir: FS_RPC_WORKDIR_SENTINEL, relPath });
  if (finalStat.type !== 'file' || finalStat.size !== stat.size || finalStat.mtimeMs !== stat.mtimeMs) {
    throw new FileServiceError('SOURCE_CHANGED', 'source changed while verifying its content');
  }
  return hash.digest('hex');
}

async function fingerprintSource({ sendPush, registerStream, to, relPath, chunkBytes, maxTransferBytes, signalCancelled }) {
  const stream = new RelayFileServiceStream({ sendPush, to });
  registerStream?.(stream);
  const client = new FileServiceClient({ stream, requestTimeoutMs: 20_000 });
  try {
    await client.connect();
    const stat = await requestSource(client, relPath);
    if (stat.size > maxTransferBytes) {
      throw new FileServiceError('FILE_TOO_LARGE', `file is ${stat.size} bytes, limit is ${maxTransferBytes}`);
    }
    const sha256 = await fingerprintWithClient(client, stat, relPath, chunkBytes, signalCancelled);
    return { ...stat, sha256 };
  } finally {
    client.dispose();
  }
}

/**
 * Stream source chunks from startOffset through the original FileServiceClient.
 * onSource is called once with the validated initial metadata; onChunk receives
 * every byte slice and is responsible for durable persistence.
 */
async function streamSourceChunks({
  sendPush, registerStream, to, relPath, chunkBytes, maxTransferBytes, startOffset,
  expectedSource, onChunk, signalCancelled,
}) {
  const stream = new RelayFileServiceStream({ sendPush, to });
  registerStream?.(stream);
  const client = new FileServiceClient({ stream, requestTimeoutMs: 20_000 });
  try {
    await client.connect();
    const stat = await requestSource(client, relPath);
    if (stat.size > maxTransferBytes) {
      throw new FileServiceError('FILE_TOO_LARGE', `file is ${stat.size} bytes, limit is ${maxTransferBytes}`);
    }
    if (expectedSource && (stat.size !== expectedSource.size || stat.mtimeMs !== expectedSource.mtimeMs)) {
      throw new FileServiceError('SOURCE_CHANGED', 'source size or mtime changed since the transfer started');
    }
    let offset = startOffset;
    let chunks = 0;
    while (offset < stat.size) {
      if (await signalCancelled?.()) throw new TransferCancelled();
      const length = Math.min(chunkBytes, stat.size - offset);
      const chunk = await client.request('readFileChunk', {
        workdir: FS_RPC_WORKDIR_SENTINEL,
        relPath,
        offset,
        length,
      });
      if (chunk.size !== stat.size || chunk.mtimeMs !== stat.mtimeMs) {
        throw new FileServiceError('SOURCE_CHANGED', 'source size or mtime changed during transfer');
      }
      const bytes = Buffer.from(chunk.dataBase64 ?? '', 'base64');
      if (bytes.length === 0 || bytes.length > length || offset + bytes.length > stat.size) {
        throw new FileServiceError('INTEGRITY_MISMATCH', 'daemon returned an out-of-range chunk');
      }
      await onChunk(bytes, offset);
      offset += bytes.length;
      if (++chunks > 65536) throw new FileServiceError('INTEGRITY_MISMATCH', 'too many chunks');
    }
    const finalStat = await client.request('stat', { workdir: FS_RPC_WORKDIR_SENTINEL, relPath });
    if (finalStat.type !== 'file' || finalStat.size !== stat.size || finalStat.mtimeMs !== stat.mtimeMs) {
      throw new FileServiceError('SOURCE_CHANGED', 'source changed after the last chunk');
    }
    return { ...stat, chunks, startOffset };
  } finally {
    client.dispose();
  }
}

function transferView(journal) {
  return {
    transferId: journal.transferId,
    status: journal.status,
    target: journal.target,
    path: journal.relPath,
    destination: journal.destination,
    receivedBytes: journal.receivedBytes ?? journal.confirmedBytes ?? 0,
    confirmedBytes: journal.confirmedBytes ?? 0,
    totalBytes: journal.totalBytes ?? 0,
    source: journal.source ?? null,
    sourceSha256: journal.sourceSha256 ?? null,
    error: journal.error ?? null,
    recoverable: journal.status !== 'completed' && journal.status !== 'cancelled'
      && RECOVERABLE.has(journal.error?.code),
    updatedAt: journal.updatedAt,
  };
}

export async function listTransfers(receiveDir) {
  const dir = transferDir(receiveDir);
  let entries;
  try {
    entries = await readdir(dir);
  } catch (error) {
    if (error?.code === 'ENOENT') return [];
    throw error;
  }
  const transfers = [];
  for (const name of entries) {
    if (!name.endsWith('.json')) continue;
    try {
      transfers.push(JSON.parse(await readFile(path.join(dir, name), 'utf8')));
    } catch {
      // A corrupt journal is not a transfer the operator can resume.
    }
  }
  return transfers.sort((a, b) => String(b.updatedAt).localeCompare(String(a.updatedAt))).map(transferView);
}

export async function cancelTransfer(receiveDir, transferId) {
  if (!TRANSFER_ID.test(String(transferId))) throw new FileServiceError('BAD_REQUEST', 'invalid transfer id');
  const journal = await readJournal(receiveDir, transferId);
  if (!journal) throw new FileServiceError('TRANSFER_NOT_FOUND', 'transfer journal not found');
  if (journal.status === 'completed') throw new FileServiceError('ALREADY_COMPLETED', 'transfer already completed');
  if (journal.status === 'cancelled') return { ...transferView(journal), alreadyCancelled: true };
  if (journal.status === 'in_progress' && pidAlive(journal.pid)) {
    await ensureTransferDir(receiveDir);
    await writeFile(cancelPath(receiveDir, transferId), 'cancel\n', { mode: 0o600, flag: 'w' });
    return { ...transferView(journal), cancelRequested: true };
  }
  const release = await acquireTransferLock(receiveDir, transferId);
  try {
    const current = await readJournal(receiveDir, transferId);
    if (!current) throw new FileServiceError('TRANSFER_NOT_FOUND', 'transfer journal not found');
    if (current.status === 'completed') throw new FileServiceError('ALREADY_COMPLETED', 'transfer already completed');
    if (current.status === 'cancelled') return { ...transferView(current), alreadyCancelled: true };
    await unlink(partPath(receiveDir, transferId)).catch(() => undefined);
    await unlink(cancelPath(receiveDir, transferId)).catch(() => undefined);
    current.status = 'cancelled';
    current.pid = null;
    current.error = { code: 'CANCELLED', message: 'transfer cancelled by operator' };
    await writeJournal(receiveDir, current);
    return { ...transferView(current), alreadyCancelled: false };
  } finally {
    await release();
  }
}

/**
 * Run or resume one resumable download.  Existing CLI fields (size, sha256,
 * chunks, destination, source, integrity) remain; a `transfer` object adds the
 * journal id, status, confirmed offset and progress counters.
 */
export async function runResumableDownload(options) {
  const transferId = options.transferId ?? `tr-${randomUUID()}`;
  if (!TRANSFER_ID.test(transferId)) throw new FileServiceError('BAD_REQUEST', 'invalid transfer id');
  await ensureTransferDir(options.receiveDir);
  const release = await acquireTransferLock(options.receiveDir, transferId);
  try {
    return await runResumableDownloadLocked({ ...options, transferId });
  } finally {
    await release();
  }
}

async function runResumableDownloadLocked({
  sendPush, registerStream, controller, to, relPath, dest, receiveDir, receiveRootReal,
  chunkBytes, maxTransferBytes, expectSha256, transferId,
  progressFile, onProgress,
}) {
  const destinationPath = resolveReceivePath(receiveDir, dest || path.basename(relPath));
  const destination = path.relative(path.resolve(receiveDir), destinationPath).split(path.sep).join('/');

  let journal = await readJournal(receiveDir, transferId);
  let resumed = false;
  let startOffset = 0;
  let handle = null;
  let partHasher = createHash('sha256');
  let pendingSync = 0;

  if (journal) {
    if (journal.target !== to || journal.relPath !== relPath || journal.destination !== destination
      || (journal.expectedSha256 ?? null) !== (expectSha256 ?? null)) {
      throw new FileServiceError('TRANSFER_MISMATCH', 'transfer id belongs to a different target, path, destination or digest');
    }
    if (journal.status === 'completed') {
      const destinationPath = path.join(path.resolve(receiveDir), ...destination.split('/'));
      const info = await lstat(destinationPath).catch(() => null);
      const bytes = info?.isFile() && !info.isSymbolicLink() ? await readFile(destinationPath) : null;
      if (!bytes || (journal.localSha256 && sha256Hex(bytes) !== journal.localSha256)) {
        throw new FileServiceError('COMPLETED_FILE_MISSING', 'completed transfer destination is missing or changed');
      }
      return {
        size: journal.totalBytes,
        sha256: journal.localSha256,
        chunks: 0,
        destination: journal.destination,
        source: journal.source,
        integrity: {
          mode: journal.expectedSha256 ? 'expected_sha256' : 'local_only',
          expectedSha256: journal.expectedSha256 ?? null,
          localSha256: journal.localSha256,
          sourceSha256: journal.sourceSha256 ?? null,
          sourceVerified: Boolean(journal.sourceSha256),
          localCopyVerified: true,
          caveat: 'The original daemon has no source-signed manifest.',
        },
        transfer: { ...transferView(journal), alreadyCompleted: true, resumed: true, resumeOffset: journal.confirmedBytes },
      };
    }
    if (journal.status === 'cancelled') throw new FileServiceError('TRANSFER_CANCELLED', 'transfer was cancelled; start a new transfer');
    if (!journal.sourceSha256 || !journal.partSha256) {
      await unlink(partPath(receiveDir, transferId)).catch(() => undefined);
      journal.status = 'failed';
      journal.error = { code: 'PARTIAL_INVALID', message: 'partial data or source version proof is missing; start a new transfer' };
      journal.pid = null;
      await writeJournal(receiveDir, journal);
      throw new FileServiceError('PARTIAL_INVALID', 'partial data or source version proof is missing; start a new transfer');
    }
    if (journal.pid && journal.pid !== process.pid && pidAlive(journal.pid)) {
      throw new FileServiceError('TRANSFER_ACTIVE', 'another process is running this transfer');
    }
    let partSize = await partSizeOf(receiveDir, transferId);
    if (partSize === null && (journal.confirmedBytes ?? 0) === 0) {
      await writeFile(partPath(receiveDir, transferId), '', { mode: 0o600, flag: 'w' });
      partSize = 0;
    }
    if (partSize === null || partSize < (journal.confirmedBytes ?? 0)) {
      await unlink(partPath(receiveDir, transferId)).catch(() => undefined);
      journal.status = 'failed';
      journal.error = { code: 'PARTIAL_MISSING', message: 'partial data is missing; start a new transfer' };
      journal.pid = null;
      await writeJournal(receiveDir, journal);
      throw new FileServiceError('PARTIAL_MISSING', 'partial data is missing; start a new transfer');
    }
    if (partSize > (journal.confirmedBytes ?? 0)) {
      const handle = await open(partPath(receiveDir, transferId), 'r+');
      try {
        await handle.truncate(journal.confirmedBytes ?? 0);
      } finally {
        await handle.close();
      }
    }
    const existingPart = await readFile(partPath(receiveDir, transferId));
    if (existingPart.length !== (journal.confirmedBytes ?? 0)
      || sha256Hex(existingPart) !== journal.partSha256) {
      await unlink(partPath(receiveDir, transferId)).catch(() => undefined);
      journal.status = 'failed';
      journal.error = { code: 'PARTIAL_INVALID', message: 'partial data does not match its recorded hash; start a new transfer' };
      journal.pid = null;
      await writeJournal(receiveDir, journal);
      throw new FileServiceError('PARTIAL_INVALID', 'partial data does not match its recorded hash; start a new transfer');
    }
    partHasher = createHash('sha256').update(existingPart);
    resumed = true;
    startOffset = journal.confirmedBytes ?? 0;
    journal.receivedBytes = journal.confirmedBytes ?? 0;
    journal.status = 'in_progress';
    journal.pid = process.pid;
    journal.error = null;
    await writeJournal(receiveDir, journal);
    await writeProgressFile(progressFile, journal);
  }

  const emitProgress = (journalValue) => {
    if (!onProgress) return;
    try {
      onProgress(progressSnapshot(journalValue));
    } catch {
      // Progress output must never break the transfer.
    }
  };

  try {
    const source = await fingerprintSource({
      sendPush, registerStream, to, relPath, chunkBytes, maxTransferBytes,
      signalCancelled: () => cancelled(receiveDir, transferId),
    });
    if (journal) {
      if (journal.totalBytes !== source.size || journal.source?.mtimeMs !== source.mtimeMs
        || journal.sourceSha256 !== source.sha256) {
        throw new FileServiceError('SOURCE_CHANGED', 'source content changed since the transfer started');
      }
      if (expectSha256 && source.sha256 !== expectSha256) {
        throw new FileServiceError('INTEGRITY_MISMATCH', 'source content does not match the expected SHA-256');
      }
      journal.receivedBytes = journal.confirmedBytes ?? 0;
      await writeJournal(receiveDir, journal);
      await writeProgressFile(progressFile, journal);
    } else {
      if (expectSha256 && source.sha256 !== expectSha256) {
        throw new FileServiceError('INTEGRITY_MISMATCH', 'source content does not match the expected SHA-256');
      }
      journal = {
        v: 1,
        transferId,
        status: 'in_progress',
        controller,
        target: to,
        relPath,
        destination,
        totalBytes: source.size,
        chunkBytes,
        confirmedBytes: 0,
        receivedBytes: 0,
        source: { size: source.size, mtimeMs: source.mtimeMs },
        sourceSha256: source.sha256,
        partSha256: sha256Hex(Buffer.alloc(0)),
        expectedSha256: expectSha256 ?? null,
        localSha256: null,
        pid: process.pid,
        createdAt: new Date().toISOString(),
        updatedAt: new Date().toISOString(),
        error: null,
      };
      await writeFile(partPath(receiveDir, transferId), '', { mode: 0o600, flag: 'w' });
      await writeJournal(receiveDir, journal);
      await writeProgressFile(progressFile, journal);
      emitProgress(journal);
    }
    const result = await streamSourceChunks({
      sendPush,
      registerStream,
      to,
      relPath,
      chunkBytes,
      maxTransferBytes,
      startOffset,
      expectedSource: { size: source.size, mtimeMs: source.mtimeMs },
      onChunk: async (bytes, offset) => {
        if (!handle) {
          handle = await open(partPath(receiveDir, transferId), 'a', 0o600);
        }
        let written = 0;
        while (written < bytes.length) {
          const result = await handle.write(bytes, written, bytes.length - written);
          if (!result.bytesWritten) throw new FileServiceError('INTEGRITY_MISMATCH', 'partial file write made no progress');
          written += result.bytesWritten;
        }
        partHasher.update(bytes);
        journal.receivedBytes = offset + bytes.length;
        pendingSync += bytes.length;
        if (pendingSync >= SYNC_BATCH_BYTES) {
          await handle.sync();
          journal.partSha256 = partHasher.copy().digest('hex');
          journal.confirmedBytes = journal.receivedBytes;
          pendingSync = 0;
          await writeJournal(receiveDir, journal);
          await writeProgressFile(progressFile, journal);
          emitProgress(journal);
        }
      },
      signalCancelled: () => cancelled(receiveDir, transferId),
    });

    if (handle) {
      await handle.sync();
      journal.partSha256 = partHasher.copy().digest('hex');
      journal.confirmedBytes = journal.receivedBytes ?? result.size;
      pendingSync = 0;
      await writeJournal(receiveDir, journal);
      await writeProgressFile(progressFile, journal);
      emitProgress(journal);
      await handle.close();
      handle = null;
    }
    if (journal.confirmedBytes !== result.size) {
      throw new FileServiceError('INTEGRITY_MISMATCH', `partial size ${journal.confirmedBytes} != source size ${result.size}`);
    }
    const part = await readFile(partPath(receiveDir, transferId));
    if (part.length !== result.size) throw new FileServiceError('INTEGRITY_MISMATCH', 'partial file size mismatch');
    const localSha256 = sha256Hex(part);
    if (expectSha256 && localSha256 !== expectSha256) {
      throw new FileServiceError('INTEGRITY_MISMATCH', 'downloaded bytes do not match the expected SHA-256');
    }
    const finalSource = await fingerprintSource({
      sendPush,
      registerStream,
      to,
      relPath,
      chunkBytes,
      maxTransferBytes,
      signalCancelled: () => cancelled(receiveDir, transferId),
    });
    if (finalSource.sha256 !== journal.sourceSha256) {
      throw new FileServiceError('SOURCE_CHANGED', 'source content changed during transfer; no destination was written');
    }
    if (localSha256 !== finalSource.sha256) {
      throw new FileServiceError('PARTIAL_INVALID', 'partial data does not match the current source; start a new transfer');
    }
    const written = await safeReceiveFile(
      receiveDir,
      destination,
      part,
      { size: result.size, sha256: localSha256 },
      receiveRootReal,
    );
    await unlink(partPath(receiveDir, transferId)).catch(() => undefined);
    await unlink(cancelPath(receiveDir, transferId)).catch(() => undefined);
    journal.status = 'completed';
    journal.pid = null;
    journal.confirmedBytes = result.size;
    journal.totalBytes = result.size;
    journal.localSha256 = localSha256;
    journal.error = null;
    journal.completedAt = new Date().toISOString();
    await writeJournal(receiveDir, journal);
    await writeProgressFile(progressFile, journal);
    emitProgress(journal);
    return {
      size: result.size,
      sha256: localSha256,
      chunks: result.chunks,
      destination: written.destination,
      source: { size: result.size, mtimeMs: result.mtimeMs, metadataStableDuringRead: true, snapshotGuarantee: false },
      integrity: {
        mode: expectSha256 ? 'expected_sha256' : 'local_only',
        expectedSha256: expectSha256 ?? null,
        localSha256,
        sourceSha256: journal.sourceSha256,
        sourceVerified: true,
        localCopyVerified: true,
        caveat: expectSha256
          ? 'The expected digest was supplied by the operator; the source and destination content were also matched to it. The original daemon has no source-signed manifest.'
          : 'The source content fingerprint was read through the same file service and matched against the written content. The original daemon has no source-signed manifest.',
      },
      transfer: {
        ...transferView(journal),
        resumed,
        resumeOffset: result.startOffset,
      },
    };
  } catch (error) {
    if (handle) await handle.close().catch(() => undefined);
    const code = error instanceof TransferCancelled ? 'CANCELLED' : (error?.code ?? 'FAILED');
    if (journal) {
      if (code === 'CANCELLED' || code === 'SOURCE_CHANGED' || code === 'INTEGRITY_MISMATCH'
        || code === 'FILE_TOO_LARGE' || code === 'PARTIAL_MISSING' || code === 'PARTIAL_INVALID') {
        await unlink(partPath(receiveDir, transferId)).catch(() => undefined);
      }
      journal.status = code === 'CANCELLED' ? 'cancelled' : 'failed';
      journal.pid = null;
      journal.error = { code, message: error instanceof Error ? error.message : String(error) };
      await writeJournal(receiveDir, journal);
      await writeProgressFile(progressFile, journal);
      emitProgress(journal);
    }
    await unlink(cancelPath(receiveDir, transferId)).catch(() => undefined);
    if (error instanceof Error) error.transferId = journal?.transferId ?? transferId;
    if (code === 'CANCELLED') {
      const cancelledError = new FileServiceError('CANCELLED', 'transfer cancelled; partial data was removed');
      cancelledError.transferId = journal?.transferId ?? transferId;
      throw cancelledError;
    }
    throw error;
  }
}
