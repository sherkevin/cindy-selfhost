# 自建设备连接：Device Link 与 Agent-Net 接入自建身份

本目录把仓库里已有的两个上游中转接起来，不复制、不重写中转：

- `packages/device-link-relay`：同账号设备配对、WebSocket 路由、设备证书、移除设备；
- `packages/agent-net-relay`：私有网络引导、设备证书、加密数据报、目录、移除设备；
- `packages/remote-file-service` + `packages/file-browser-core`：受 workdir 约束的文件浏览/读取协议与路径安全。

两个上游中转本身已经可以自建，但都缺少与**本仓库自建账号服务**的连接点：

| 上游能力 | 现状 | 本目录补的缺口 |
| --- | --- | --- |
| Device Link 主人账号 | `relay init` 要求静态的 `--owner-user`、设备凭证哈希、主人公钥和证书；设备凭证只在配对流程里产生 | 用自建账号的 `/v1/me` 作为账号来源；每个自建账号自动获得一对中转，设备 ID 必须来自该账号的登录会话 |
| Device Link 发现与配对 | `/relay/info`、加入码、申请、主人同意、长轮询、`CindyRelay` 凭证都已实现 | 网关按自建账号签发加入资料，并在账号成员明确同意后才签发成员证书 |
| Agent-Net 网络 | `startAgentNetRelay({mode:'self-hosted', bootstrap})` 要求预先给定根公钥、主人证书和配对秘密 | 网关为每个自建账号建立私有网络，把加入码分发给账号设备，再用账号批准加入 |
| 账号目录 | 官方客户端把 `relay.offers.v1` / `relay.join.v1` 存在 Chat Server 的 preferences；本仓库原先没有该路由 | 新增独立的 `selfhost/chat/preferences.py`，由 `server.py` 两行挂载；网关仍负责中转配对和成员证书 |
| 撤销 | 两个中转的 `DELETE /devices/{id}` 会断开现有会话并让旧凭证失效 | 网关把一次账号级撤销同时落到两个中转 |

**网关不是中转。** 设备直接连接嵌入的、未修改的上游中转处理 WebSocket 和 REST；网关只负责账号认证、目录、签发/批准和撤销。

## 固定 v0.1.150 客户端的发现契约

上游客户端不读本网关的 REST 目录，而是读 Chat Server 的账号私有 preferences。现在补齐的是该契约本身：

```text
GET  /v1/preferences[?key=<key>]  -> [{"key","value","revision"}, ...]
POST /v1/preferences              -> {"key","value","revision"}
      body: {operationId, key, expectedRevision, value}
```

- 凭据选择账号；带不同的 `X-Chat-Actor` 会得到 `403 ACCOUNT_SCOPE_REQUIRED`，不能借用账号偏好。
- revision 不符返回 `409 REVISION_CONFLICT`，重复的 `operationId` 加相同 body 返回原结果，加不同 body 返回 `409 OPERATION_CONFLICT`。
- 每次成功写入向 `actor:<账号>` 追加 `preference.changed` 事件，其他同账号设备据此重读。
- `relay.offers.v1` / `relay.join.v1` 的格式、合并和过期规则仍由上游 `packages/device-link/src/relayAccountDirectory.ts` 决定；本次没有另造格式。

`selfhost/chat/preferences.py` 是独立模块；共享文件 `selfhost/chat/server.py` 只有两行接入（import 与 `install_preferences(app, store)`）。其他候选如果同时改 `server.py`，需要 controller 合并这三处上下文。

## 当前预览的信任模型

- 自建 Chat Server 的访问令牌是账号凭据；网关每请求调用 `GET /v1/me`，不自行解析或缓存账号令牌。
- 令牌带登录设备时，注册的 `deviceId` 必须与 `/v1/me` 的 `deviceId` 一致，否则 `403 DEVICE_SESSION_MISMATCH`。
- 每个账号的中转主人身份（Device Link 主人种子、Agent-Net 根种子与主人身份）由网关生成并保存在 `stateDir/device-state.json`（0600）。这是第一版预览的取舍：账号批准由网关代为签名。正式版本应把 Device Link 主人签名密钥移到主人自己的电脑，由主人电脑本地签发证书。
- 加入资料只在账号请求中返回；跨账号即使拿到加入码，上游 Device Link 中转仍以 `ACCOUNT_MISMATCH` 拒绝。
- 撤销后 Relay 凭证立即返回 401，已建立的 WebSocket 以 4410 断开，Agent-Net 会话同样以 4410 断开。

## 构建

需要 Node 20 或更新版本（上游验证过 Node 24），以及固定在 `selfhost/UPSTREAM.json` 的 Cindy 源码检出。依赖不写进仓库：

```sh
npm install --prefix /path/on/data/disk/aindy-device-deps --no-package-lock \
  ws@8.21.1 jose@6.2.3 esbuild@0.28.1 ignore@7.0.5

node selfhost/device/build.mjs \
  --upstream /path/to/cindy-v0.1.150 \
  --deps /path/on/data/disk/aindy-device-deps/node_modules \
  --out /path/on/data/disk/aindy-device-dist
```

构建从固定提交 `49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815` 的 Git 对象读取 `device-link-protocol`、`device-link`、`device-link-relay`、`agent-net-protocol`、`device-link-sharing`、`agent-net-relay`、`file-browser-core`、`remote-file-service`，以及固定客户端的 `apps/desktop/src/main/device-link/relayAccountPreferences.ts`。该文件依赖的三个 Electron 服务在提取目录里由 `selfhost/tests/device_preview_preferences_stub.mjs` 替身提供，只用于测试，不进入网关。用 esbuild 生成：

- `gateway.mjs`：账号网关；
- `worker.mjs`：单设备 worker 进程（加入、保持连接、收发、重连、撤销退出；可选受 workdir 约束的文件浏览/传输）；
- `smoke.mjs`：第一版中转/数据面自测；
- `discovery.mjs`：固定客户端 preferences 发现与加入路径自测；
- `build.json`：固定提交、依赖版本和每个产物的 SHA-256。

源码目录只读，构建不会修改它。

## 运行

1. 启动自建 Chat Server，并准备账号（参见 `selfhost/chat/README.md`）：

   ```sh
   python3 selfhost/chat/server.py --db /path/on/data/disk/chat.sqlite init-user "Alice"
   python3 selfhost/chat/server.py --db /path/on/data/disk/chat.sqlite serve --port 3018
   ```

2. 复制 `device.config.example.json`，填 `chatBaseUrl`、`stateDir` 和监听地址，然后：

   ```sh
   node /path/on/data/disk/aindy-device-dist/gateway.mjs \
     --config /path/on/data/disk/device.config.json
   ```

   `relay.port` / `agentNet.port` 为 `0` 时每个账号使用随机回环端口；端口会写回状态并出现在注册响应中。对局域网或公网设备发布时，设置 `relay.publicUrl` / `agentNet.publicUrl`，并用前置代理把这两个地址转发到网关所在机器。

   两台物理机的预览还需要操作者显式放宽监听：把 `listen.host`、`relay.host`、`agentNet.host` 改为该机的局域网地址（或 `0.0.0.0`），把 `publicUrl` 写成另一台机器可达的地址，并在代理层提供 TLS。本次测试始终使用回环地址和随机端口，没有验证物理网络、防火墙、NAT 或证书。

## 独立两 worker 预览栈

`selfhost/device/preview.mjs` 把账号、Chat Server、网关和两个上游中转收进一个工作目录，默认全部监听 `127.0.0.1`。不需要系统安装或全局配置；`down` 后目录仍可复用。

```sh
WORK=/path/on/data/disk/aindy-preview

# 1) 构建（输出到工作目录，不写仓库）
node selfhost/device/preview.mjs build \
  --upstream /path/to/cindy-v0.1.150 \
  --deps /path/on/data/disk/aindy-device-deps/node_modules \
  --out "$WORK/dist"

# 2) 启动；首次会创建 accounts.json（0600）并分配固定端口（ports.json）
node selfhost/device/preview.mjs up --work "$WORK" \
  --python /path/to/venv/bin/python \
  --accounts "Alpha Owner,Beta Owner"

# 3) 检查状态 / 停止
node selfhost/device/preview.mjs status --work "$WORK"
node selfhost/device/preview.mjs down   --work "$WORK"
```

`up` 只打印 Chat/网关地址和账号 actorId；账号令牌在 `$WORK/accounts.json`（0600），CLI 从不打印。设备 worker 用令牌文件启动，避免把令牌放进命令行：

```sh
node selfhost/device/preview.mjs token --work "$WORK" --account 0 --out "$WORK/alpha.token"
chmod 600 "$WORK/alpha.token"

cp selfhost/device/worker.config.example.json "$WORK/worker-alpha-phone.json"
# 填 gatewayUrl、tokenFile、deviceId、deviceName、stateDir，然后：
node "$WORK/dist/worker.mjs" --config "$WORK/worker-alpha-phone.json"
```

Worker 是独立长驻进程，stdout 每行一个 JSON 事件，stdin 接受控制命令：

- 事件：`starting`、`registered`、`pending`、`ready`（device-link/agent-net 各一条）、`worker-ready`、`received`、`agent-received`、`sent`、`relay-error`、`closed`、`reconnecting`、`revoked`、`stopped`；
- 命令：`{"type":"send","to":"alpha-laptop","text":"hello","id":"m1"}`、`{"type":"send-agent",...}`、`{"type":"status"}`、`{"type":"stop"}`。

### 配对、重连与撤销

同一账号下每台设备是一个 worker：

```sh
# 设备启动后打印 pending。列出并批准（verifyCode 供操作者核对）
node selfhost/device/preview.mjs pair    --work "$WORK" --account 0
node selfhost/device/preview.mjs approve --work "$WORK" --device alpha-phone --account 0

# 撤销
node selfhost/device/preview.mjs revoke  --work "$WORK" --device alpha-phone --account 0
```

- **进程重启**：`kill` 或 `{"type":"stop"}` 停止 worker，再用同一份配置/stateDir 启动；worker 读到 active 状态后复用 `worker-state.json` 的凭证，不重新配对。
- **中转栈重启**：`preview.mjs down` 后 `preview.mjs up`，固定端口和网关状态复用；worker 自动重连（Device Link 和 Agent-Net 独立退避）。
- **撤销**：两个中转立即断开该设备的现有会话（4410），旧 `CindyRelay` 凭证返回 401；worker 打印 `revoked` 后退出，其他 worker 继续通信。
- **认证与隔离**：所有设备动作都要 Bearer 账号令牌；无效令牌在注册阶段 `401 INVALID_TOKEN`；另一个账号的令牌不能批准/查看本账号设备。`up`、`status` 和 worker 配置只使用回环地址。
- **端口**：`ports.json` 固定 Chat、网关、Device Link 和 Agent-Net 端口，保证 `down/up` 后 worker 的保存地址仍有效。预览栈按一个会注册设备的活动账号分配固定中转端口；第二个会注册设备的账号应使用独立工作目录/网关实例，或改用随机端口并接受重连地址变化。

### 设备间受控文件浏览与传输（N06）

需要在设备间浏览或接收文件时，操作员可在两端显式添加下面的 `fileService` 配置。请为 `workdir` 和 `receiveDir` 选择由该操作员控制的专用目录。传输过程中，应保持源文件、目录和父目录的位置稳定。其他本机进程能够改名、移出目录或替换源文件时，请先把待发送文件放入独立目录。接收端的描述符会跟随本机已移动的目录，发送端则会为不同分片分别打开源文件。

上游 file-service 的原始传输是 SSH exec 的 stdio NDJSON。本包没有改它的协议或安全层，而是在 worker 内用内存 `PassThrough` 跑同一个 `runFileService`，把它的 JSON-RPC 请求/响应封装进 Device Link 的 `invoke`/`invoke-result` 帧；每次分片最大 64 KiB。固定源码没有提供 Device Link 原生文件通道，这是本预览新增的最小适配层，不是另一个 relay。

```json
"fileService": {
  "workdir": "/absolute/path/on/data3/files/phone",
  "receiveDir": "/absolute/path/on/data3/files/laptop/received",
  "maxPreviewBytes": 65536,
  "maxTransferBytes": 1048576,
  "chunkBytes": 65536
}
```

- workdir 由目标 worker 配置固定；对端只能给 workdir 相对路径，不能传自己的 `workdir`。
- 允许的 peer 操作只有 `list`、`preview`、`open`、`chunk`。没有写、删、改名、搜索、watch 或任意命令。
- 传输由控制方发起 `fs-transfer`；目标先返回 sender manifest（大小、mtime、整文件 SHA-256、分片大小），再按配置分片返回 base64 数据。每片携带 `expectedSize`/`expectedMtimeMs`，目标发现文件在接收中变化就返回 `METADATA_CHANGED`；控制方同时限制单片长度、累计字节和 manifest 大小。
- 控制方重算 SHA-256 后写入自己的 `receiveDir`，再读回校验。目标、传输、落盘三处 SHA 必须一致。
- Linux 接收端逐级打开并固定目录，拒绝跟随最终文件及父目录的符号链接。文件先写入同目录的新临时文件，完成后原子改名，并再次校验大小和 SHA-256。缺少所需文件描述符支持的平台会拒绝接收。
- `preview` 走上游 `readFile`，二进制文件返回 `BINARY_FILE`；`fs-transfer` 可传二进制，但 manifest 大小必须不超过 `maxTransferBytes`。
- 没有 `fileService` 配置的 worker 默认不提供文件服务：目标返回 `FILE_SERVICE_DISABLED`，控制方也不会发起或落盘。
- `..`、绝对路径、workdir 内指向外部的 symlink 由上游拒绝；控制方 `dest` 也必须落在自己的 `receiveDir` 内。
- 撤销目标设备后，控制方得到 `DEVICE_OFFLINE`，旧 `CindyRelay` 凭证 401。

Controller 命令（stdin JSON）：

```json
{"type":"fs-list","to":"alpha-file-phone","path":".","id":"l1"}
{"type":"fs-preview","to":"alpha-file-phone","path":"notes/readme.txt","id":"p1"}
{"type":"fs-transfer","to":"alpha-file-phone","path":"data/payload.bin","dest":"from-phone/payload.bin","id":"t1"}
```

## 账号级接口

所有 `/v1/device/*` 路由（除 `info`）都要求 `Authorization: Bearer <Chat Server 访问令牌>`。账号由令牌决定，不能带在路径或请求体里。

| 方法与路径 | 行为 |
| --- | --- |
| `GET /v1/device/info` | 服务名、状态 schema、能力列表；无需认证 |
| `POST /v1/device/register` | 首次登记设备并返回一次性加入资料；`deviceId` 缺省时用会话设备。已激活设备直接返回状态；`{"rejoin":true}` 重新发加入资料 |
| `GET /v1/device/pending` | 本账号在两个中转上等待同意的申请 |
| `POST /v1/device/authorize` | `{"deviceId":"..."}`：校验申请里的 Device Link 配对证明和 Agent-Net 加入证明，签发成员证书并批准两个中转 |
| `GET /v1/device/devices` | 本账号已登记设备、配对状态和两个中转的在线状态；不跨账号 |
| `POST /v1/device/devices/{id}/revoke` | 从两个中转移除该设备、断开现有会话、让旧凭证失效；设备记录变为 `revoked` |
| `GET /v1/device/account` | 本账号的中转地址、网络 ID 和根公钥（不含任何秘密） |

### 单台设备的加入顺序

1. 设备用账号令牌调用 `POST /v1/device/register`。响应里有：
   - `account.actorId`；
   - `relay { baseUrl, relayId, ownerPublicKey, joinCode, pairSecret }`；
   - `agentNet { baseUrl, networkId, rootPublicKey, joinCode, pairingSecret }`；
   - `device.status === "pending"`。
2. Device Link：设备生成自己的 Ed25519 签名密钥，用 `pairSecret` 对 `{relayId, deviceId, publicKey}` 做 HMAC，向 `baseUrl/api/device-link/relay/pair` 提交 `{code, deviceId, deviceName, platform, appVersion, accountUserId, publicKey, proof}`，拿回 `requestId/pollToken/verifyCode`。
3. Agent-Net：设备生成自己的身份，用 `createJoinRequest(identity, networkId, joinCode, name, pairingSecret)` 向 `baseUrl/api/agent-net/join` 提交申请。
4. 同一账号调用 `POST /v1/device/authorize {deviceId}`。网关核对两份证明，向两个中转提交成员证书。设备随后分别长轮询：
   - Device Link：`GET baseUrl/api/device-link/relay/pair/{requestId}?wait=20`，请求头 `X-Cindy-Relay-Poll-Token`；
   - Agent-Net：`POST baseUrl/api/agent-net/join/status`。
5. 设备拿到 `CindyRelay <凭证>` 和成员证书后，按上游线协议连接 `/api/device-link/ws`，或用 `AgentNetClient` 连接 `/api/agent-net/ws`。

`selfhost/tests/device_preview.mjs` 是上述流程的可执行示例，同时是双设备、双账号冒烟。`selfhost/tests/device_preview_discovery.mjs` 则运行固定 v0.1.150 客户端的发现代码：

- `apps/desktop/src/main/device-link/relayAccountPreferences.ts`：真实的 preferences HTTP 读写、revision 重试和 operationId；
- `packages/device-link/src/relayAccountDirectory.ts`：真实的 `relay.offers.v1` / `relay.join.v1` 解析、合并和序列化；
- `packages/device-link/src/selfHostedRelay.ts`：真实的加入链接解析、配对申请、等待批准和证书核对。

## 自测

```sh
/path/to/venv/bin/python selfhost/tests/device_preview.py \
  --upstream /path/to/cindy-v0.1.150 \
  --deps /path/on/data/disk/aindy-device-deps/node_modules \
  --work /path/on/data/disk/device-preview-run
```

测试会启动真实的 Chat Server、网关和两个上游中转，使用两个不同的自建账号、四个设备 ID（Alpha 三个、Beta 一个）和随机回环端口，验证：

- 会话设备绑定：带设备的令牌不能登记另一个 `deviceId`；
- 同账号三台设备的登记、发现、授权；
- 账号目录隔离与跨账号访问拒绝（错误账号凭证连接 401、错误账号批准 404、泄漏加入码仍 `ACCOUNT_MISMATCH`）；
- 正确的 Device Link 配对证明；错误的 Agent-Net 配对证明被拒绝；
- Device Link 不透明帧双向发送、远端控制开关 `REMOTE_DISABLED`、断开后 `DEVICE_OFFLINE` 与重连恢复；
- Agent-Net 目录、X25519/AES-GCM 加密数据报双向发送和重连；
- 撤销后两个中转的在线会话都以 4410 关闭，旧 Device Link 凭证 401，旧 Agent-Net 设备 401，其他设备继续通信；
- 网关重启后从磁盘重新打开同一对中转和账号目录，已撤销设备不复活；
- 固定客户端 preferences 契约：写入/读取中转 offer、owner 经 `relay.join.v1` 回写链接、加入方经原版 `submitRelayPairRequest` / `waitForRelayApproval` 取回凭证、revision 冲突、operationId 幂等、`preference.changed` 推送、跨账号隔离；
- 驱动接触过的所有主机都是回环地址，`officialEndpointsContacted: false`。

测试输出只含状态、哈希和计数，不打印账号令牌、设备凭证、配对秘密或私钥。

### 两 worker 部署自测

```sh
/path/to/venv/bin/python selfhost/tests/device_preview_workers.py \
  --upstream /path/to/cindy-v0.1.150 \
  --deps /path/on/data/disk/aindy-device-deps/node_modules \
  --work /path/on/data/disk/device-workers-run
```

该测试通过 `preview.mjs` 自己启动/停止栈，然后启动三个独立 worker 进程（`alpha-partner`、`alpha-phone`、`alpha-laptop`），验证：

- `preview.mjs up/status/down` 的启动、停止和固定端口；
- 三个 worker 分别登记、列出 pending、经 CLI 批准并 `worker-ready`；
- partner→phone→laptop→partner 的真实 Device Link 双向消息，以及 phone→partner 的 Agent-Net 加密数据报；
- `down`/`up` 后两个通道自动重连并继续收发；
- 单个 worker 进程重启后复用已批准凭证并继续收发；
- 撤销 laptop 后 4410 关闭、旧凭证 401、`DEVICE_OFFLINE`，其余 worker 继续通信；
- 另一账号令牌批准返回 `DEVICE_NOT_REGISTERED`，无效令牌 worker 注册 `401 INVALID_TOKEN`；
- 所有端点与 worker 配置均为回环地址。

日志、worker 事件流和 `evidence.json` 保留在工作目录；事件文件不包含凭证或令牌。

### 文件浏览/传输自测

```sh
/path/to/venv/bin/python selfhost/tests/device_preview_files.py   --upstream /path/to/cindy-v0.1.150   --deps /path/on/data/disk/aindy-device-deps/node_modules   --work /path/on/data/disk/device-files-run
```

该测试创建两个不同的合成 workdir（`files/phone`、`files/laptop`）、一个无文件服务的对照 worker，共三个独立进程，经实际本地 Device Link 验证：目录列表、文本预览、200000 字节合成二进制按 16 KiB 分 13 片传输、三处 SHA-256 一致、二进制预览拒绝、`../`、绝对路径、目标 workdir 内 symlink escape、控制方 `dest` 越界、接收目录父/最终 symlink 拒绝、超出 `maxTransferBytes` 的 manifest 在接收前拒绝、无文件服务的默认关闭、外部内容未进入任何事件流、撤销后 `DEVICE_OFFLINE`/401，以及另一设备文件仍可读。所有内容为合成数据，不读取用户文件，不开放公网端口。

## 已知边界

- **固定客户端的 preferences 路径已按原版代码验证，但原生 GUI 尚未运行。** `relay.offers.v1` / `relay.join.v1` 的写入、读取、加入链接、pair 请求、等待批准和证书核对都执行了固定 v0.1.150 源文件；但桌面/手机的 Electron/Expo 界面、登录和完整安装包仍未启动。
- **测试里的 owner 侧仍由网关签发一次性加入资料。** 正式桌面主人应在自己的电脑上生成加入码并用本地主人密钥签发证书；本预览为最小可用保留了网关代签的边界，没有把主人私钥暴露给设备。
- **中转主人密钥在网关进程内。** 见上文信任模型；这是为了先让账号级批准可用，不代表最终安全模型。
- **每账号一个 Device Link 中转。** 上游 Device Link 中转是单主人账号模型；跨账号共享仍走上游官方线路，本预览未实现，也不会把跨账号帧放进自建中转。`preview.mjs` 的固定端口栈也只为一个会注册设备的活动账号分配中转端口；第二个活动账号需另开工作目录/网关实例。
- **worker 是协议级设备客户端。** 它证明真实中转上的双进程收发、重连和撤销，但不是 Cindy 桌面/手机界面；GUI 的登录、系统安全存储、深链和安装包仍未验收。
- **只有回环/前置代理。** 网关默认监听 `127.0.0.1`，没有 TLS、ACME、推送和媒体生产配置；对外发布需要操作者自行加反向代理并设置 `publicUrl`。
- **未验收真机/物理机。** 本次验证的是上游中转、固定客户端协议代码和真实 HTTP/WebSocket 数据面；两台物理电脑、真机界面、完整安装包和公网网络仍需单独验收。
- **文件服务为只读、非通用文件系统。** 当前 bridge 只开放 list/preview/transfer（open/chunk），没有写、删、改名、搜索、watch、断点续传或目录压缩；传输上限默认 4 MiB（测试配置 1 MiB）。它不是 SSH 文件服务，也不替代 `maker-remote-ssh`。
- **安全接收写入目前是 Linux 实现。** 使用 `/proc/self/fd` 固定目录、`O_NOFOLLOW`、临时文件与原子 rename；没有该能力的平台会 fail closed（`UNSAFE_PLATFORM`），不会退回仅字符串检查的写入。Windows reparse point、macOS 和其它平台的等价安全写仍需单独实现与验收。
- **仍是回环协议级验收。** 未在两台物理设备、原生 GUI、Windows 文件系统或公网环境运行；这些属于后续真机/物理设备测试。
- **未覆盖媒体/大文件与丢包重传。** Device Link 媒体、Agent-Net 附件和 `media-v2` 没有纳入本次冒烟；Agent-Net 数据报的完整性由 X25519 + AES-GCM 在接收端校验，但本次没有模拟丢包来观察上层重传。这两项需要各自的验收记录。
- **未实现账号删除或设备重新登记为 `revoked` 后恢复。** 撤销后需使用新的设备 ID，或由操作者清理该账号状态。
- **共享 chat 文件冲突。** `selfhost/chat/server.py` 增加了 `from preferences import install_preferences` 和 `install_preferences(app, store)` 两行；`selfhost/chat/preferences.py` 是新文件。若与其他候选的 chat 改动同时合入，需要 controller 处理 `server.py` 的上下文合并。

## 与验收项的关系

本目录对应功能矩阵中的 N01（设备注册、发现、授权与连接）和 N02（Agent-Net、文件与实时中转）的自建部分。它不修改 `selfhost/parity/features.tsv`，也不把 N01/N02 标成完整通过：真机界面、公网中转、文件传输和完整安装包仍未覆盖。
