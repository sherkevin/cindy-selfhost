/**
 * Operator-facing read-only device file workflow.
 *
 * Invoked through `preview.mjs file ...`.  It reuses the operator device's
 * existing approved Device Link identity (worker config + worker-state.json),
 * the pinned v0.1.150 FileServiceClient and the explicit originalRpc bridge.
 *
 * Commands:
 *   targets                       list approved devices of this account
 *   list    --to ID [--path DIR]  list a target directory
 *   preview --to ID --path FILE   preview text (byte-bounded, UTF-8 safe)
 *   download --to ID --path FILE [--dest REL] [--expect-sha256 HEX]
 *   verify  --path LOCAL [--expect-sha256 HEX]
 *   info    --to ID               handshake the target's original RPC bridge
 *
 * Only listDir/stat/readFile/readFileChunk are used.  No write, delete, rename,
 * search or watch.  The original daemon has no source-signed manifest: without
 * --expect-sha256 the evidence is explicitly "local_only".
 */
import { createHash, randomUUID } from 'node:crypto';
import { lstat, readFile } from 'node:fs/promises';
import path from 'node:path';
import WebSocket from 'ws';
import { FileServiceError, prepareReceiveRoot, resolveReceivePath } from './file-service.mjs';
import { cancelTransfer, listTransfers, runResumableDownload } from './file-transfer.mjs';
import {
  FS_RPC_OUT,
  callOriginalFileService,
  downloadOriginalFile,
} from './file-service-rpc.mjs';

const SHA256 = /^[0-9a-f]{64}$/;
const APP_VERSION = 'aindy-operator-file-cli';

function parseArgs(argv) {
  const args = { _: [] };
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (!arg.startsWith('--')) {
      args._.push(arg);
      continue;
    }
    const name = arg.slice(2);
    const value = argv[i + 1];
    if (value === undefined || value.startsWith('--')) {
      args[name] = true;
      continue;
    }
    args[name] = value;
    i++;
  }
  return args;
}

const jsonMode = process.argv.includes('--json');
const args = parseArgs(process.argv.slice(2));
const command = args._[0];

function out(value, human) {
  if (jsonMode) process.stdout.write(JSON.stringify(value, null, 2) + '\n');
  else process.stdout.write((human ?? JSON.stringify(value, null, 2)) + '\n');
}

class CliError extends Error {
  constructor(code, message, extra = {}) {
    super(message);
    this.code = code;
    this.extra = extra;
  }
}

function fail(code, message, extra = {}) {
  throw new CliError(code, message, extra);
}

function sha256(bytes) {
  return createHash('sha256').update(bytes).digest('hex');
}

async function loadOperator(work, controller, configOverride) {
  const configPath = configOverride
    ? path.resolve(configOverride)
    : path.join(work, 'workers', `${controller}.json`);
  let config;
  try {
    config = JSON.parse(await readFile(configPath, 'utf8'));
  } catch {
    fail('CONTROLLER_NOT_FOUND', `找不到操作员设备配置 ${configPath}`);
  }
  if (!config.stateDir) fail('CONTROLLER_INVALID', '控制器配置缺少 stateDir');
  const statePath = path.join(config.stateDir, 'worker-state.json');
  let state;
  try {
    state = JSON.parse(await readFile(statePath, 'utf8'));
  } catch {
    fail('CONTROLLER_NOT_PAIRED', `找不到已批准设备状态 ${statePath}；请先完成配对`);
  }
  if (!state.relay?.credential || !state.relay?.baseUrl) fail('CONTROLLER_INVALID', '设备状态缺少 relay 凭证');
  if (state.deviceId !== config.deviceId) fail('CONTROLLER_INVALID', '设备状态与配置的 deviceId 不一致');
  return { config, state, configPath, statePath };
}

async function relayDirectory(state) {
  let response;
  try {
    response = await fetch(`${state.relay.baseUrl}/api/device-link/devices`, {
      headers: { authorization: `CindyRelay ${state.relay.credential}` },
      signal: AbortSignal.timeout(10_000),
    });
  } catch (error) {
    fail('RELAY_UNAVAILABLE', `无法读取中转设备目录: ${error instanceof Error ? error.message : String(error)}`, {
      guidance: '检查自建网关和 Device Link relay 是否运行；必要时 preview.mjs up 后重试。',
      relayFallback: false,
    });
  }
  if (!response.ok) {
    fail('RELAY_UNAVAILABLE', `中转设备目录返回 HTTP ${response.status}`, {
      guidance: '检查自建网关和 Device Link relay 是否运行；必要时 preview.mjs up 后重试。',
      relayFallback: false,
    });
  }
  const body = await response.json().catch(() => null);
  return Array.isArray(body?.devices) ? body.devices : [];
}

const AUTHORIZATION_GUIDANCE = {
  config: '操作员配置需保留 gatewayUrl 与 tokenFile（或 token）。可用 preview.mjs token --work <work> --account 0 --out <文件> 重新导出令牌。',
  rejected: '账号服务拒绝了当前令牌。重新导出有效令牌或重新登录后再试。',
  mismatch: '请选用批准此操作员设备的账号令牌，或切换到该账号已配对的操作员配置。',
  unavailable: '自建 Chat/网关不可用。先运行 preview.mjs status；必要时运行 preview.mjs up，恢复后重试。',
  pending: '设备已登记但尚未获得账号批准。运行 preview.mjs approve --work <work> --device <deviceId> --account 0 后再试。',
  revoked: '该设备已被撤销。需要新的 deviceId 重新配对，旧设备不能继续使用。',
  relayOnly: 'relay 目录中的成员不能替代账号授权记录。请回到账号目录完成登记/批准或重新配对。',
  offline: '目标已获账号批准但当前离线。启动目标 worker，或改用另一台已批准设备。',
};

function authorizationFailure(code, message, guidance, extra = {}) {
  return { ok: false, code, message, guidance, relayFallback: false, ...extra };
}

async function accountAuthorization(operator) {
  const config = operator.config;
  if (!config?.gatewayUrl) {
    return authorizationFailure('AUTHORIZATION_CONFIG_MISSING', '控制器配置缺少 gatewayUrl', AUTHORIZATION_GUIDANCE.config);
  }
  let token = config.token;
  if (!token && config.tokenFile) {
    try {
      token = (await readFile(path.resolve(config.tokenFile), 'utf8')).trim();
    } catch (error) {
      return authorizationFailure('AUTHORIZATION_CONFIG_MISSING', `无法读取操作员令牌文件: ${error instanceof Error ? error.message : String(error)}`, AUTHORIZATION_GUIDANCE.config);
    }
  }
  if (!token) {
    return authorizationFailure('AUTHORIZATION_CONFIG_MISSING', '控制器配置没有可用账号令牌', AUTHORIZATION_GUIDANCE.config);
  }
  let response;
  try {
    response = await fetch(`${String(config.gatewayUrl).replace(/\/+$/, '')}/v1/device/devices`, {
      headers: { authorization: `Bearer ${token}` },
      signal: AbortSignal.timeout(10_000),
    });
  } catch (error) {
    return authorizationFailure('ACCOUNT_SERVICE_UNAVAILABLE', `无法连接账号服务: ${error instanceof Error ? error.message : String(error)}`, AUTHORIZATION_GUIDANCE.unavailable);
  }
  if (response.status === 401 || response.status === 403) {
    return authorizationFailure('AUTHORIZATION_REJECTED', `账号服务拒绝了当前令牌（HTTP ${response.status}）`, AUTHORIZATION_GUIDANCE.rejected);
  }
  if (!response.ok) {
    return authorizationFailure('ACCOUNT_SERVICE_UNAVAILABLE', `账号服务返回 HTTP ${response.status}`, AUTHORIZATION_GUIDANCE.unavailable);
  }
  const body = await response.json().catch(() => null);
  if (!body || !Array.isArray(body.devices)) {
    return authorizationFailure('ACCOUNT_SERVICE_UNAVAILABLE', '账号服务返回了无法识别的设备目录', AUTHORIZATION_GUIDANCE.unavailable);
  }
  const paired = operator.state.relay;
  if (!paired.relayId || !paired.ownerPublicKey) {
    return authorizationFailure('AUTHORIZATION_CONFIG_MISSING', '已配对操作员状态缺少中转身份', AUTHORIZATION_GUIDANCE.config);
  }
  if (body.account?.relay?.relayId !== paired.relayId || body.account?.relay?.ownerPublicKey !== paired.ownerPublicKey) {
    return authorizationFailure('AUTHORIZATION_ACCOUNT_MISMATCH', '当前账号与已配对操作员设备不匹配', AUTHORIZATION_GUIDANCE.mismatch);
  }
  return { ok: true, devices: body.devices, account: body.account };
}

function requireAccountAuthorization(auth) {
  if (!auth.ok) {
    fail(auth.code, auth.message, { guidance: auth.guidance, relayFallback: false });
  }
  return auth.devices;
}

function authorizationState(device) {
  return typeof device?.status === 'string' ? device.status : 'unknown';
}

function stateGuidance(state) {
  if (state === 'pending') return AUTHORIZATION_GUIDANCE.pending;
  if (state === 'revoked') return AUTHORIZATION_GUIDANCE.revoked;
  if (state === 'active') return null;
  return AUTHORIZATION_GUIDANCE.relayOnly;
}

function mergeAccountTargets(operator, account, relay) {
  const relayById = new Map(relay.map((device) => [device.deviceId, device]));
  return account
    .filter((device) => device.deviceId !== operator.state.deviceId)
    .map((device) => {
      const view = relayById.get(device.deviceId);
      const authorization = authorizationState(device);
      return {
        deviceId: device.deviceId,
        name: device.name,
        platform: device.platform,
        authorization,
        online: view ? Boolean(view.online) : null,
        usable: authorization === 'active' && Boolean(view?.online),
        guidance: stateGuidance(authorization),
      };
    });
}

async function requireAuthorizedTarget(operator, targetId) {
  if (targetId === operator.state.deviceId) fail('TARGET_SELF', '不能用操作员自身作为文件目标');
  const auth = await accountAuthorization(operator);
  const account = requireAccountAuthorization(auth);
  const device = account.find((entry) => entry.deviceId === targetId);
  if (!device) {
    fail('TARGET_NOT_AUTHORIZED', `目标 ${targetId} 在本账号没有授权记录；relay 成员不能替代账号 active 状态`, {
      authorization: 'relay-only-or-unknown',
      guidance: AUTHORIZATION_GUIDANCE.relayOnly,
      relayFallback: false,
    });
  }
  const authorization = authorizationState(device);
  if (authorization !== 'active') {
    fail('TARGET_NOT_AUTHORIZED', `目标 ${targetId} 当前授权状态为 ${authorization}`, {
      authorization,
      guidance: stateGuidance(authorization),
      relayFallback: false,
    });
  }
  let relay;
  try {
    relay = await relayDirectory(operator.state);
  } catch (error) {
    fail('RELAY_UNAVAILABLE', error instanceof Error ? error.message : String(error), {
      guidance: AUTHORIZATION_GUIDANCE.unavailable,
      authorization,
    });
  }
  const view = relay.find((entry) => entry.deviceId === targetId);
  if (!view?.online) {
    fail('TARGET_OFFLINE', `目标 ${targetId} 已获账号批准但当前离线`, {
      authorization,
      guidance: AUTHORIZATION_GUIDANCE.offline,
    });
  }
  return view;
}

async function connectOperator(config, state) {
  return new Promise((resolve, reject) => {
    const socket = new WebSocket(`${state.relay.baseUrl.replace(/^http/, 'ws')}/api/device-link/ws`, {
      headers: { authorization: `CindyRelay ${state.relay.credential}` },
    });
    const timer = setTimeout(() => {
      socket.terminate();
      reject(new Error('relay hello timed out'));
    }, 15_000);
    const handlers = {
      push: [],
      error: [],
      closed: [],
    };
    const pushIds = new Map();
    const streams = new Map();
    const sendPush = (to, payload, stream = null) => {
      if (socket.readyState !== WebSocket.OPEN) return false;
      const id = `rpc-${stream ? stream.sessionId : 'out'}-${randomUUID()}`;
      if (stream) pushIds.set(id, stream);
      try {
        socket.send(JSON.stringify({ v: 1, kind: 'push', id, dst: to, payload }));
      } catch {
        if (stream) pushIds.delete(id);
        return false;
      }
      return true;
    };
    const register = (stream) => {
      if (!stream) return;
      streams.set(stream.sessionId, stream);
      stream.onClose(() => {
        streams.delete(stream.sessionId);
        for (const [id, active] of pushIds) if (active === stream) pushIds.delete(id);
      });
    };
    socket.on('open', () => {
      socket.send(JSON.stringify({
        v: 1,
        kind: 'hello',
        payload: {
          deviceName: config.deviceName || config.deviceId,
          platform: config.platform || process.platform,
          appVersion: APP_VERSION,
          remoteControlEnabled: false,
          busy: false,
        },
      }));
    });
    socket.on('message', (raw) => {
      let message;
      try {
        message = JSON.parse(raw.toString());
      } catch {
        return;
      }
      if (message.kind === 'hello-ack') {
        clearTimeout(timer);
        resolve({ socket, sendPush, register, streams });
        return;
      }
      if (message.kind === 'relay-error') {
        if (typeof message.id === 'string') {
          const stream = pushIds.get(message.id);
          if (stream) {
            pushIds.delete(message.id);
            const dst = message.payload?.dst ?? message.dst;
            if (!dst || dst === stream.to) {
              stream.remoteError(new Error(message.payload?.code ?? 'OPERATION_FAILED'));
              stream.failure = { code: message.payload?.code ?? 'OPERATION_FAILED', message: 'relay rejected the file stream' };
            }
          }
        }
        for (const cb of handlers.error) cb(message);
        return;
      }
      if (message.kind === 'presence-changed') {
        const deviceId = message.payload?.deviceId;
        if (typeof deviceId === 'string' && message.payload?.online === false) {
          for (const stream of streams.values()) {
            if (stream.to === deviceId) {
              stream.remoteError(new FileServiceError('DEVICE_OFFLINE', 'target device went offline'));
            }
          }
        }
        return;
      }
      if (message.kind === 'push') {
        const payload = message.payload ?? {};
        if (payload.channel !== FS_RPC_OUT) return;
        const stream = streams.get(payload.session);
        if (!stream || message.src !== stream.to) return;
        if (payload.kind === 'data' && typeof payload.dataBase64 === 'string') {
          stream.receive(Buffer.from(payload.dataBase64, 'base64'));
        } else if (payload.kind === 'closed') {
          stream.remoteClose({ code: 0, signal: null, reason: payload.reason ?? 'CLOSED' });
        } else if (payload.kind === 'error') {
          stream.failure = { code: payload.code ?? 'FILE_SERVICE_ERROR', message: payload.message ?? 'file RPC failed' };
          stream.remoteError(new Error(payload.message ?? payload.code ?? 'file RPC failed'));
        }
      }
    });
    socket.on('close', (code) => {
      clearTimeout(timer);
      for (const stream of streams.values()) stream.remoteClose({ code, signal: null, reason: 'RELAY_CLOSED' });
      reject(new Error(`relay closed (${code})`));
    });
    socket.on('error', (error) => {
      clearTimeout(timer);
      reject(error);
    });
  });
}

function connectFailure(outcome) {
  return outcome.results.find((entry) => entry.method === 'connect' && entry.ok === false) ?? null;
}

function mapTargetError(error, stream) {
  const relayCode = stream?.failure?.code;
  if (relayCode === 'DEVICE_OFFLINE') return 'TARGET_OFFLINE';
  if (relayCode === 'REMOTE_DISABLED') return 'TARGET_REMOTE_DISABLED';
  if (relayCode === 'CHANNEL_ERROR' || relayCode === 'CHANNEL_CLOSED') return 'TARGET_OFFLINE';
  if (relayCode) return relayCode;
  return error?.code ?? 'FAILED';
}

async function withOperator(work, controller, target, fn, configOverride) {
  const operator = await loadOperator(work, controller, configOverride);
  await requireAuthorizedTarget(operator, target);
  const connection = await connectOperator(operator.config, operator.state).catch((error) => {
    fail('RELAY_UNAVAILABLE', error instanceof Error ? error.message : String(error), {
      guidance: AUTHORIZATION_GUIDANCE.unavailable, relayFallback: false,
    });
  });
  try {
    return await fn(operator, connection);
  } finally {
    try {
      connection.socket.close();
    } catch {
      // already closed
    }
  }
}

const TRANSFER_GUIDANCE = {
  SOURCE_CHANGED: '源文件内容或版本已变化（内容指纹不一致，size/mtime 也可能变化）；旧临时片段已删除；请重新发起新的 transfer，不会拼接旧残片。',
  CANCELLED: '传输已取消，临时片段已清理；可用同一目的地重新下载。',
  PARTIAL_MISSING: '临时片段缺失，无法安全续传；请重新发起新的 transfer。',
  PARTIAL_INVALID: '临时片段与记录的哈希不一致，已丢弃；请重新发起新的 transfer。',
  TRANSFER_ACTIVE: '该 transfer 正在另一个进程运行；先等待完成或取消，再重试。',
  TRANSFER_CANCELLED: '该 transfer 已取消；请使用新的 transfer。',
  COMPLETED_FILE_MISSING: '已完成记录对应的目标文件缺失或被改动；请重新发起新的 transfer。',
  TRANSFER_MISMATCH: 'transfer-id 对应的目标、路径、目的地或期望摘要不一致。',
  DEVICE_OFFLINE: '目标离线；恢复后用同一 transfer-id 继续。',
  TARGET_OFFLINE: '目标离线；恢复后用同一 transfer-id 继续。',
  CHANNEL_CLOSED: '连接中断；恢复后用同一 transfer-id 继续。',
  CHANNEL_ERROR: '连接中断；恢复后用同一 transfer-id 继续。',
  RELAY_UNAVAILABLE: '中转不可达；恢复后用同一 transfer-id 继续。',
  TIMEOUT: '读取超时；恢复后用同一 transfer-id 继续。',
  NOT_CONNECTED: '中转未连接；恢复后用同一 transfer-id 继续。',
};

function integrityLabel(integrity) {
  if (!integrity) return '未知';
  if (integrity.mode === 'expected_sha256') return '已知期望摘要核对通过';
  return integrity.sourceVerified
    ? '来源内容指纹与落盘内容一致（原版 daemon 无签名清单）'
    : '仅本机接收与落盘比对（原版 daemon 无来源签名清单）';
}

async function commandIdentity(work, controller, configOverride) {
  const operator = await loadOperator(work, controller, configOverride);
  const auth = await accountAuthorization(operator);
  const devices = requireAccountAuthorization(auth);
  const state = operator.state;
  const self = devices.find((device) => device.deviceId === state.deviceId);
  if (self?.status !== 'active') {
    fail('CONTROLLER_NOT_AUTHORIZED', '当前账号目录没有此操作员设备的有效批准。', { relayFallback: false });
  }
  const account = auth.account;
  if (!state.agentNet?.networkId || !state.agentNet.rootPublicKey) {
    fail('AUTHORIZATION_CONFIG_MISSING', '已配对操作员状态缺少 Agent-Net 身份。', { relayFallback: false });
  }
  if (account.agentNet?.networkId !== state.agentNet.networkId
      || account.agentNet.rootPublicKey !== state.agentNet.rootPublicKey) {
    fail('AUTHORIZATION_ACCOUNT_MISMATCH', '账号与本地 Agent-Net 配对身份不一致。', {
      guidance: AUTHORIZATION_GUIDANCE.mismatch, relayFallback: false,
    });
  }
  function publicIdentity({ relay, agentNet }) {
    return {
      relayId: relay.relayId, ownerPublicKey: relay.ownerPublicKey, baseUrl: relay.baseUrl,
      agentNet: { networkId: agentNet.networkId, rootPublicKey: agentNet.rootPublicKey, baseUrl: agentNet.baseUrl },
    };
  }
  const payload = {
    ok: true, command: 'identity', controller: state.deviceId, authorization: self.status,
    paired: publicIdentity(state), account: { actorId: account.actorId, ...publicIdentity(account) }, matches: true,
  };
  out(payload, [
    `操作员设备：${operator.state.deviceId}`,
    `Device Link 中转：${state.relay.relayId}`,
    `中转主人公钥：${state.relay.ownerPublicKey}`,
    `Agent-Net 网络：${state.agentNet.networkId}`,
    `网络根公钥：${state.agentNet.rootPublicKey}`,
    '身份一致：是',
  ].join('\n'));
}

async function commandTargets(work, controller, configOverride) {
  const operator = await loadOperator(work, controller, configOverride);
  const auth = await accountAuthorization(operator);
  const account = requireAccountAuthorization(auth);
  const relay = await relayDirectory(operator.state);
  const rows = mergeAccountTargets(operator, account, relay);
  const human = rows.map((row) => {
    const authLabel = row.authorization === 'active' ? '已批准' : row.authorization === 'pending' ? '待批准' : row.authorization === 'revoked' ? '已撤销' : '未知授权';
    const onlineLabel = row.online === null ? '在线未知' : row.online ? '在线' : '离线';
    const usable = row.usable ? '可读' : '不可读';
    return `${usable}  ${row.deviceId}  ${row.name}  ${authLabel}  ${onlineLabel}${row.guidance ? `  ${row.guidance}` : ''}`;
  }).join('\n');
  out({
    ok: true,
    command: 'targets',
    controller: operator.state.deviceId,
    authorizationSource: 'account',
    relayFallback: false,
    relayAvailable: true,
    targets: rows,
  }, human);
}

async function commandList(work, controller, configOverride, to, relPath) {
  await withOperator(work, controller, to, async (operator, connection) => {
    let stream = null;
    let outcome;
    try {
      outcome = await callOriginalFileService({
        sendPush: connection.sendPush,
        to,
        calls: [{ method: 'listDir', params: { workdir: '@target-workdir', relPath: relPath ?? '' } }],
        onStream: (value) => {
          stream = value;
          connection.register(value);
        },
      });
    } catch (error) {
      fail(mapTargetError(error, stream), error instanceof Error ? error.message : String(error));
    }
    const result = outcome.results.find((entry) => entry.method === 'listDir');
    if (!result?.ok) {
      const failure = connectFailure(outcome);
      fail(mapTargetError(new Error(failure?.message ?? result?.message), stream), failure?.message ?? result?.message ?? '目录读取失败');
    }
    out({
      ok: true, command: 'list', controller: operator.state.deviceId, target: to,
      path: relPath ?? '', entries: result.result.entries,
    }, result.result.entries.map((entry) => `${entry.type === 'directory' ? 'd' : 'f'}  ${entry.size.toString().padStart(10)}  ${entry.relPath}`).join('\n'));
  }, configOverride);
}

async function commandPreview(work, controller, configOverride, to, relPath) {
  await withOperator(work, controller, to, async (operator, connection) => {
    let stream = null;
    let outcome;
    try {
      outcome = await callOriginalFileService({
        sendPush: connection.sendPush,
        to,
        calls: [
          { method: 'stat', params: { workdir: '@target-workdir', relPath } },
          { method: 'readFile', params: { workdir: '@target-workdir', relPath } },
          { method: 'stat', params: { workdir: '@target-workdir', relPath } },
        ],
        onStream: (value) => {
          stream = value;
          connection.register(value);
        },
      });
    } catch (error) {
      fail(mapTargetError(error, stream), error instanceof Error ? error.message : String(error));
    }
    const result = outcome.results.find((entry) => entry.method === 'readFile');
    if (!result?.ok) {
      const failure = connectFailure(outcome);
      fail(mapTargetError(new Error(failure?.message ?? result?.message), stream), failure?.message ?? result?.message ?? '预览失败');
    }
    const stats = outcome.results.filter((entry) => entry.method === 'stat');
    if (stats.length !== 2 || !stats[0].ok || !stats[1].ok) fail('STAT_UNAVAILABLE', '无法核对预览前后的源文件元数据');
    const initial = stats[0].result;
    const final = stats[1].result;
    if (initial.size !== final.size || initial.mtimeMs !== final.mtimeMs || result.result.size !== initial.size) {
      fail('SOURCE_CHANGED', '预览期间源文件 size/mtime 发生变化；未返回可能过时的内容');
    }
    const content = result.result.content;
    const localSha256 = sha256(Buffer.from(content, 'utf8'));
    const payload = {
      ok: true,
      command: 'preview',
      controller: operator.state.deviceId,
      target: to,
      path: relPath,
      content,
      size: result.result.size,
      mtimeMs: result.result.mtimeMs,
      truncated: Boolean(result.result.truncated),
      source: { size: initial.size, mtimeMs: initial.mtimeMs, metadataStableDuringRead: true, snapshotGuarantee: false },
      integrity: {
        mode: 'preview_local_hash_only',
        localSha256,
        caveat: result.result.truncated
          ? '这是按预览上限截断的文本，不是完整文件摘要。'
          : '这是本次返回文本的摘要，不是原版 daemon 签发的来源清单。',
      },
    };
    out(payload, [
      `预览 ${relPath}：${Buffer.byteLength(content, 'utf8')} 字节${payload.truncated ? '（已截断）' : ''}`,
      `本机内容 SHA-256：${localSha256}`,
      payload.integrity.caveat,
      '---',
      content,
    ].join('\n'));
  }, configOverride);
}

async function commandDownload(work, controller, configOverride, to, relPath, dest, expected, transferId, progressFile, showProgress) {
  if (expected !== undefined && !SHA256.test(String(expected))) fail('BAD_EXPECTED_SHA256', '--expect-sha256 必须是 64 位小写十六进制 SHA-256');
  if (transferId !== undefined && !/^[A-Za-z0-9][A-Za-z0-9_-]{7,63}$/.test(String(transferId))) {
    fail('BAD_TRANSFER_ID', '--transfer-id 必须是 8 到 64 位字母、数字、下划线或连字符');
  }
  await withOperator(work, controller, to, async (operator, connection) => {
    const fileConfig = operator.config.fileService;
    if (!fileConfig?.receiveDir) fail('CONTROLLER_INVALID', '控制器配置缺少 fileService.receiveDir');
    const receiveRootReal = await prepareReceiveRoot(fileConfig.receiveDir).catch((error) => {
      fail(error?.code ?? 'RECEIVE_DIR_UNAVAILABLE', error instanceof Error ? error.message : String(error));
    });
    const predicted = (() => {
      try {
        return resolveReceivePath(fileConfig.receiveDir, dest || path.basename(relPath));
      } catch {
        return null;
      }
    })();
    const hashRegular = async (file) => {
      if (!file) return null;
      const info = await lstat(file).catch(() => null);
      if (!info?.isFile() || info.isSymbolicLink()) return null;
      return readFile(file).then(sha256).catch(() => null);
    };
    const before = await hashRegular(predicted);
    const progress = showProgress
      ? (snapshot) => process.stderr.write(JSON.stringify({ type: 'progress', ...snapshot }) + '\n')
      : null;
    let stream = null;
    try {
      const result = await runResumableDownload({
        sendPush: connection.sendPush,
        registerStream: (value) => {
          stream = value;
          connection.register(value);
        },
        controller: operator.state.deviceId,
        to,
        relPath,
        dest,
        receiveDir: fileConfig.receiveDir,
        receiveRootReal,
        chunkBytes: fileConfig.chunkBytes ?? 64 * 1024,
        maxTransferBytes: fileConfig.maxTransferBytes ?? 4 * 1024 * 1024,
        expectSha256: expected,
        transferId,
        progressFile,
        onProgress: progress,
      });
      const t = result.transfer;
      out({
        ok: true,
        command: 'download',
        controller: operator.state.deviceId,
        target: to,
        sourceDevice: to,
        path: relPath,
        ...result,
        receivedBytes: t.receivedBytes,
        totalBytes: t.totalBytes,
        status: t.status,
        transferId: t.transferId,
      }, [
        `来源设备：${to}`,
        `已接收/总字节：${t.receivedBytes}/${t.totalBytes}`,
        `目的地：${result.destination}`,
        `传输状态：${t.status}${t.alreadyCompleted ? '（已完成，重复请求幂等）' : ''}`,
        `transferId：${t.transferId}${t.resumed ? `，已确认偏移 ${t.resumeOffset}` : ''}`,
        `SHA-256：${result.sha256}`,
        `完整性证据：${integrityLabel(result.integrity)}`,
        result.integrity.caveat,
      ].join('\n'));
    } catch (error) {
      const after = await hashRegular(predicted);
      const code = mapTargetError(error, stream);
      fail(code, error instanceof Error ? error.message : String(error), {
        target: to,
        path: relPath,
        transferId: error?.transferId ?? transferId ?? null,
        guidance: TRANSFER_GUIDANCE[code] ?? null,
        destinationUnchanged: before === after,
        destinationExistedBefore: before !== null,
        destinationExistsAfter: after !== null,
        progressFile: progressFile ?? null,
      });
    }
  }, configOverride);
}

async function commandTransfers(work, controller, configOverride) {
  const operator = await loadOperator(work, controller, configOverride);
  const receiveDir = operator.config.fileService?.receiveDir;
  if (!receiveDir) fail('CONTROLLER_INVALID', '控制器配置缺少 fileService.receiveDir');
  const transfers = await listTransfers(receiveDir);
  out({ ok: true, command: 'transfers', controller: operator.state.deviceId, transfers },
    transfers.map((t) => `${t.status.padEnd(11)} ${t.transferId}  ${t.receivedBytes}/${t.totalBytes}  ${t.target}:${t.path} -> ${t.destination}${t.recoverable ? '  可恢复' : ''}`).join('\n'));
}

async function commandCancel(work, controller, configOverride, transferId) {
  if (!transferId) fail('USAGE', 'cancel 需要 --transfer-id');
  const operator = await loadOperator(work, controller, configOverride);
  const receiveDir = operator.config.fileService?.receiveDir;
  if (!receiveDir) fail('CONTROLLER_INVALID', '控制器配置缺少 fileService.receiveDir');
  const result = await cancelTransfer(receiveDir, transferId);
  out({ ok: true, command: 'cancel', controller: operator.state.deviceId, ...result },
    result.cancelRequested ? `已请求取消 ${transferId}` : `已取消 ${transferId}`);
}

async function commandVerify(work, controller, configOverride, localPath, expected) {
  if (expected !== undefined && !SHA256.test(String(expected))) fail('BAD_EXPECTED_SHA256', '--expect-sha256 必须是 64 位小写十六进制 SHA-256');
  const bytes = await readFile(path.resolve(localPath)).catch((error) => {
    fail('LOCAL_FILE_UNAVAILABLE', error instanceof Error ? error.message : String(error));
  });
  const localSha256 = sha256(bytes);
  const matches = expected === undefined ? null : localSha256 === expected;
  if (matches === false) fail('INTEGRITY_MISMATCH', '本机文件摘要不匹配给定期望值', { localSha256, expectedSha256: expected, size: bytes.length });
  out({
    ok: true,
    command: 'verify',
    path: localPath,
    size: bytes.length,
    integrity: {
      mode: expected === undefined ? 'local_only' : 'expected_sha256',
      expectedSha256: expected ?? null,
      localSha256,
      matches,
      caveat: '本机文件摘要只能证明当前文件内容；原版 daemon 没有来源签名清单。',
    },
  }, [
    `本机文件：${localPath}`,
    `大小：${bytes.length} 字节`,
    `SHA-256：${localSha256}`,
    expected === undefined ? '完整性证据：仅本机摘要' : '完整性证据：已知期望摘要核对通过',
  ].join('\n'));
}

async function commandInfo(work, controller, configOverride, to) {
  await withOperator(work, controller, to, async (operator, connection) => {
    let stream = null;
    let outcome;
    try {
      outcome = await callOriginalFileService({
        sendPush: connection.sendPush,
        to,
        calls: [],
        onStream: (value) => {
          stream = value;
          connection.register(value);
        },
      });
    } catch (error) {
      fail(mapTargetError(error, stream), error instanceof Error ? error.message : String(error));
    }
    const handshake = outcome.results.find((entry) => entry.method === 'handshake');
    if (!handshake?.ok) {
      const failure = connectFailure(outcome);
      fail(mapTargetError(new Error(failure?.message ?? handshake?.message), stream), failure?.message ?? handshake?.message ?? '目标没有可用的原版文件服务');
    }
    out({
      ok: true,
      command: 'info',
      controller: operator.state.deviceId,
      target: to,
      originalFileService: handshake.result,
    }, [
      `目标：${to}`,
      `原版 file-service：可用`,
      `schema：${handshake.result.schemaVersion}，bundle：${handshake.result.bundleVersion}`,
    ].join('\n'));
  }, configOverride);
}

async function main() {
  if (!command || !['targets', 'identity', 'list', 'preview', 'download', 'transfers', 'cancel', 'verify', 'info'].includes(command)) {
    fail('USAGE', '用法: preview.mjs file <targets|identity|list|preview|download|transfers|cancel|verify|info> --work <目录> --controller <设备> ...');
  }
  const work = args.work ? path.resolve(args.work) : null;
  const controller = args.controller;
  const configOverride = args.config;
  if (command === 'verify') {
    if (!args.path) fail('USAGE', 'verify 需要 --path <本机文件>');
    await commandVerify(work, controller, configOverride, args.path, args['expect-sha256']);
    return;
  }
  if (!work) fail('USAGE', '缺少 --work <预览工作目录>');
  if (!controller) fail('USAGE', '缺少 --controller <操作员设备 ID>');
  if (command === 'targets') return commandTargets(work, controller, configOverride);
  if (command === 'identity') return commandIdentity(work, controller, configOverride);
  if (command === 'transfers') return commandTransfers(work, controller, configOverride);
  if (command === 'cancel') return commandCancel(work, controller, configOverride, args['transfer-id']);
  if (!args.to) fail('USAGE', `${command} 需要 --to <已批准目标设备 ID>`);
  if (command === 'list') return commandList(work, controller, configOverride, args.to, args.path ?? '');
  if (command === 'preview') {
    if (!args.path) fail('USAGE', 'preview 需要 --path <相对文件路径>');
    return commandPreview(work, controller, configOverride, args.to, args.path);
  }
  if (command === 'download') {
    if (!args.path) fail('USAGE', 'download 需要 --path <相对文件路径>');
    return commandDownload(work, controller, configOverride, args.to, args.path, args.dest, args['expect-sha256'], args['transfer-id'], args['progress-file'], Boolean(args.progress));
  }
  if (command === 'info') return commandInfo(work, controller, configOverride, args.to);
  fail('USAGE', '未知命令');
}

try {
  await main();
} catch (error) {
  if (error instanceof CliError) {
    out({ ok: false, command, code: error.code, message: error.message, ...error.extra }, `失败 [${error.code}]: ${error.message}`);
  } else {
    out({ ok: false, command, code: 'UNEXPECTED', message: error instanceof Error ? error.message : String(error) },
      `失败 [UNEXPECTED]: ${error instanceof Error ? error.message : String(error)}`);
  }
  process.exitCode = 1;
}
