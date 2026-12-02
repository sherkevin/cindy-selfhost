# 操作员只读设备文件工作流

面向普通操作员的统一入口，建立在已有的自建配对、已批准设备和显式 `originalRpc` 开关上。它只读：列目录、预览文本、下载到操作员专用接收目录并核验；不提供写、删、改名、搜索、watch 或远控。

## 前提

- 操作员设备已经通过现有 gateway/Device Link 流程配对并由账号批准；其 `worker-state.json` 保留着设备凭证。
- 目标 worker 配置了 `fileService.originalRpc: true`。未显式开启时，目标不会提供原版协议，CLI 会报告目标没有可用文件服务，既有自定义文件服务不受影响。
- 操作员 CLI 运行期间，不要同时运行同一 deviceId 的长驻 worker：Device Link 同一身份的新连接会顶替旧连接。可以给操作员保留一个专用设备身份，或用完后再启动长驻 worker。
- 操作员配置的 `fileService.receiveDir` 是**专用接收目录**；下载只写到这里。控制器配置需保留 `tokenFile`（或 `token`）与 `gatewayUrl`，CLI 用它们读取本账号已批准设备目录；目标列表会排除操作员自身和 relay 合成 owner。
- `preview.mjs build` 会生成 `dist/file-cli.mjs`；`preview.mjs file ...` 直接转发给它。

## 命令

```sh
# 列出本账号已批准、可作为目标的设备（排除操作员自身）
node selfhost/device/preview.mjs file targets \
  --work "$WORK" --controller alpha-operator

# 目录
node selfhost/device/preview.mjs file list \
  --work "$WORK" --controller alpha-operator \
  --to alpha-phone --path notes

# 文本预览（按 maxPreviewBytes 字节截断，UTF-8 码点安全）
node selfhost/device/preview.mjs file preview \
  --work "$WORK" --controller alpha-operator \
  --to alpha-phone --path notes/readme.txt

# 下载到操作员 receiveDir；dest 是相对路径
node selfhost/device/preview.mjs file download \
  --work "$WORK" --controller alpha-operator \
  --to alpha-phone --path data/payload.bin --dest phone/payload.bin \
  --expect-sha256 <已知合成文件SHA256>

# 本地核验
node selfhost/device/preview.mjs file verify \
  --work "$WORK" \
  --path "$WORK/files/operator/received/phone/payload.bin" \
  --expect-sha256 <已知SHA256>

# 检查目标原版 file-service 是否可用
node selfhost/device/preview.mjs file info \
  --work "$WORK" --controller alpha-operator --to alpha-phone

# 核对账号中转身份与本地配对身份（Device Link 的 relayId / ownerPublicKey 和 Agent-Net 的 networkId / rootPublicKey）
node selfhost/device/preview.mjs file identity \
  --work "$WORK" --controller alpha-operator
```

全部命令支持 `--json`，便于复跑和证据采集；默认输出中文操作员文本。两台已批准设备的跨主机部署、双向业务、断开/重启/撤销旅程见 [`CROSS-HOST-JOURNEY.zh-CN.md`](CROSS-HOST-JOURNEY.zh-CN.md)。

## 设备授权状态与错误恢复

`file targets/identity/list/info/preview/download` 都先读取**账号端的权威设备授权目录**（gateway `/v1/device/devices`）。relay 在线成员、设备名和连接凭证都不能代替账号的 `active` 授权状态。目标列表会显示：

| 状态 | 含义 | 可执行文件操作 |
| --- | --- | --- |
| `active` | 账号已批准；仍需目标当前在线 | 在线时可读 |
| `pending` | 设备已登记但账号尚未批准 | 否；运行 `preview.mjs approve` |
| 已撤销 | 当前网关从账号目录移除此设备。按旧 ID 访问返回 `TARGET_NOT_AUTHORIZED` | 使用新的 deviceId 重新配对 |
| 未知/仅 relay 成员 | 没有账号授权记录 | 否；不能把 relay 成员当作已批准设备 |

授权查询失败时命令**不降级到 relay 目录**，而是返回具体错误和恢复指引：

| 错误码 | 场景 | 恢复指引 |
| --- | --- | --- |
| `AUTHORIZATION_CONFIG_MISSING` | 控制器配置缺少 `gatewayUrl` 或令牌文件不可读 | 保留 `gatewayUrl` 与 `tokenFile`；用 `preview.mjs token` 重新导出令牌 |
| `AUTHORIZATION_ACCOUNT_MISMATCH` | 当前令牌所属账号的中转身份和已配对操作员不一致 | 选择同一账号的令牌与操作员配置 |
| `AUTHORIZATION_REJECTED` | 账号服务 401/403 | 重新导出有效令牌或重新登录 |
| `ACCOUNT_SERVICE_UNAVAILABLE` | Chat/网关不可达或返回 5xx | `preview.mjs status`；必要时 `preview.mjs up` 后重试 |
| `TARGET_NOT_AUTHORIZED` | 目标 pending、revoked、只有 relay 记录 | 按返回的 `authorization`/`guidance` 批准或重新配对 |
| `TARGET_OFFLINE` | 目标已批准但当前不在线 | 启动目标 worker，或改用另一台已批准设备 |
| `TARGET_SELF` | 试图用操作员自身作为目标 | 选择另一台已批准设备 |
| `RELAY_UNAVAILABLE` | 中转目录不可达 | `preview.mjs status`/`up` 后重试 |

`targets --json` 会给出 `authorizationSource: "account"`、`relayFallback: false`、每台设备的 `authorization/online/usable/guidance`。失败响应也带 `relayFallback: false` 和 `guidance`。

## 完整性证据的含义

CLI 不把不同证据混为一谈：

| 证据 | 含义 |
| --- | --- |
| `expected_sha256` | 操作员提供了已知期望 SHA-256，下载内容与其一致。期望值来自操作员/合成 fixture，不是原版 daemon 签发的来源清单。 |
| `local_only` | 未提供期望值；控制器计算了接收字节 SHA-256，并确认落盘副本与接收字节一致。只能证明“传输与落盘一致”，不能证明来源真实性。 |
| `preview_local_hash_only` | 这是本次预览文本的摘要；若 `truncated=true`，摘要只覆盖截断后的文本，不是完整文件摘要。 |
| `SOURCE_CHANGED` | 读取期间源文件 size/mtime 与初始 `stat` 不一致；CLI 报错，不写目标文件，也不声称得到快照。成功结果只表示读取期间元数据未变（`metadataStableDuringRead`），不提供原子快照保证（`snapshotGuarantee:false`）。 |
| 中断/离线/撤权 | 目标断连、撤销或请求中断；CLI 报错，已存在的 `receiveDir` 目标文件保持不变（安全写入在完整接收、校验后才原子替换）。 |

注意：原版 v0.1.150 daemon 按请求逐片打开文件，不提供原子快照或服务端签名 manifest。对于正在编辑的源文件，CLI 只能发现元数据变化并拒绝给出完整性结论，不能保证“变化中的文件的一致快照”。

## 行为与边界

- 目标必须来自本账号已批准设备目录；离线目标返回 `TARGET_OFFLINE`，撤销后返回 `TARGET_NOT_ALLOWED`，其他目标可继续使用。
- 空闲 RPC 会话由目标按 `rpcIdleMs` 回收；控制端离线 presence 也会触发回收。
- 原版协议只开放 `handshake/listDir/stat/readFile/readFileChunk`；写方法返回 `UNKNOWN_METHOD`。
- 大小：单片 `chunkBytes`、累计/整文件 `maxTransferBytes`、预览 `maxPreviewBytes`。
- 当前验收是 Linux 回环、合成文件和独立临时账号；未接入真实物理双机、原生桌面/手机 UI 或公网。
- 安全接收写入仍只在 Linux 描述符实现上启用；其它平台 fail closed。

## 自测

```sh
/path/to/venv/bin/python selfhost/tests/device_preview_operator.py \
  --upstream /path/to/cindy-v0.1.150 \
  --deps /path/on/data/disk/aindy-device-deps/node_modules \
  --work /path/on/data3/device-operator-run
```

测试使用两个独立已批准目标，覆盖正常列目录/预览/下载/核验、已知期望摘要与仅本机证据、离线与恢复、撤销后另一目标继续、源文件编辑时 `SOURCE_CHANGED` 且不覆盖目标文件、下载中断不覆盖已有文件。证据写入工作目录的 `evidence.json`，日志在 `logs/`。

授权状态与恢复另有专项：

```sh
/path/to/venv/bin/python selfhost/tests/device_preview_operator_auth.py \
  --upstream /path/to/cindy-v0.1.150 \
  --deps /path/on/data/disk/aindy-device-deps/node_modules \
  --work /path/on/data3/device-operator-auth-run
```

覆盖已批准设备、未完成配对 `pending` 的展示与拒绝、认证令牌被拒、授权配置缺失、账号服务不可用且不回落 relay、`preview.mjs up` 恢复、批准 pending 后可用，以及恢复后另一台已批准目标继续。逐场景 JSON 保存在工作目录 `evidence/`。
