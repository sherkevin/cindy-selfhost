# 原版 remote-file-service 协议互通（只读预览）

本目录把固定 v0.1.150 的公开 `@cindy/remote-file-service/client` `FileServiceClient` 直接接到现有 Device Link，不新增 relay，不改变 Device Link 线协议，也不开放写权限。

## 复用范围

- 控制器 worker 内运行原版 `FileServiceClient`；
- 目标 worker 内运行原版 `runFileService` daemon（schema v4）；
- 原版协议是 SSH exec stdin/stdout 上的 NDJSON；本桥用两个 Device Link push 通道传递不透明 NDJSON 帧：
  - `aindy.fs.rpc.ctl.v1`：控制器 → 目标；
  - `aindy.fs.rpc.out.v1`：目标 → 控制器。
- 目标桥不信任对端 `workdir`：每个请求进入 daemon 前被改写为目标配置的固定 workdir；对端传入的 workdir 被忽略。允许的方法只有 `handshake`、`listDir`、`readFile`、`readFileChunk`、`stat`。`writeFile` / `create*` / `rename*` / `delete*` / `search*` / `watch*` / `listAllFiles` 返回 `UNKNOWN_METHOD`，不落盘。
- 沿用既有大小边界：单片不超过 `chunkBytes`，单次请求和累计读取不超过 `maxTransferBytes`；daemon 在 `readFileChunk` 返回的整文件 `size` 超过 `maxTransferBytes` 时直接报错。`readFile` 预览按 UTF-8 码点边界截断到 `maxPreviewBytes` 字节，多字节文本不会被切成替换字符或超过字节上限。
- 原版 daemon 协议没有整文件 SHA/manifest；下载由控制器对收到的字节计算 SHA-256，并与测试提供的合成 fixture 哈希核对，再交给同一安全 `receiveDir` 写入器。
- 撤销目标设备后，Device Link 以 4410/`DEVICE_OFFLINE` 结束会话，原版 `FileServiceClient` 的 pending 请求由通道关闭错误结束；没有新增撤权旁路。
- 目标端会话在空闲 `rpcIdleMs`（默认 60000ms）后自动回收；收到同账号控制端离线 presence 时立即回收其会话。关闭时清除会话定时器、请求表和流映射。
- 控制器按目标设备与 session 绑定响应；某个目标的 relay 失败只结束该目标的流和该次请求，不会关闭同时进行到其他目标的健康传输。

目标设备仅在显式设置 `fileService.originalRpc: true` 后才接受原版客户端请求。省略或设为 `false` 时，目标仍可通过已配置的自定义通道提供文件。可选用 `fileService.rpcIdleMs` 调整目标端会话空闲回收时间；默认 60000ms。

```json
"fileService": {
  "workdir": "/absolute/path/on/data3/files/phone",
  "receiveDir": "/absolute/path/on/data3/files/laptop/received",
  "maxPreviewBytes": 65536,
  "maxTransferBytes": 1048576,
  "chunkBytes": 16384,
  "originalRpc": true
}
```

## 操作员 CLI

面向普通操作员的 `preview.mjs file targets/list/preview/download/verify/info` 流程见 [`FILE-WORKFLOW.zh-CN.md`](FILE-WORKFLOW.zh-CN.md)。该 CLI 复用本桥，并把不同完整性证据区分为已知期望摘要、仅本机落盘比对和源元数据变化。

## 自测

```sh
/path/to/venv/bin/python selfhost/tests/device_preview_protocol.py \
    --upstream /path/to/cindy-v0.1.150 \
    --deps /path/on/data/disk/aindy-device-deps/node_modules \
    --work /path/on/data3/device-protocol-run
```

该测试用独立 worker 进程和合成 workdir，经真实本地 Device Link 验证：原版 `handshake`、`listDir`、`stat`、`readFile`、`readFileChunk`；文本预览与多字节 UTF-8 预览字节上限；二进制预览 `BINARY_FILE`；200000 字节二进制按 16 KiB 分 13 片下载并与 fixture SHA-256 一致；900000 字节下载与离线目标并发进行时不受影响；忽略对端 workdir；`../`、绝对路径、symlink escape 拒绝；写方法 `UNKNOWN_METHOD` 且目标无新文件；单片长度超限和整文件超过 `maxTransferBytes` 拒绝；只有显式 `originalRpc: true` 才启用，省略时既有自定义文件服务照常工作；空闲会话按 TTL 回收，控制端离线时立即回收；撤销后原版客户端失败。所有数据为合成内容，回环端口，无真实凭据。

## 兼容边界

- 原版 daemon 支持的写、删、改名、搜索、watch、`listAllFiles` 等未开放；需要这些能力时仍应使用原版 SSH 文件服务和其权限模型，而不是放宽本 Device Link 桥。
- 原版下载回执中的 `verified: true` 表示接收端复读落盘文件后，长度和 SHA-256 与接收的字节相符。若要确认内容符合已知版本，可在下载时传入独立取得的 `expectSha256`。原版 daemon 不提供整文件摘要，传输期间仍在编辑的文件无法据此确认来自同一源快照。
- 仅验证只读协议子集；原生桌面/手机、两台物理设备、Windows/macOS 文件系统与公网环境尚未验收。
