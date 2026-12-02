# 自建设备连接：Device Link 与 Agent-Net 接入自建身份

本目录把仓库里已有的两个上游中转接起来，不复制、不重写中转：

- `packages/device-link-relay`：同账号设备配对、WebSocket 路由、设备证书、移除设备；
- `packages/agent-net-relay`：私有网络引导、设备证书、加密数据报、目录、移除设备。

两个上游中转本身已经可以自建，但都缺少与**本仓库自建账号服务**的连接点：

| 上游能力 | 现状 | 本目录补的缺口 |
| --- | --- | --- |
| Device Link 主人账号 | `relay init` 要求静态的 `--owner-user`、设备凭证哈希、主人公钥和证书；设备凭证只在配对流程里产生 | 用自建账号的 `/v1/me` 作为账号来源；每个自建账号自动获得一对中转，设备 ID 必须来自该账号的登录会话 |
| Device Link 发现与配对 | `/relay/info`、加入码、申请、主人同意、长轮询、`CindyRelay` 凭证都已实现 | 网关按自建账号签发加入资料，并在账号成员明确同意后才签发成员证书 |
| Agent-Net 网络 | `startAgentNetRelay({mode:'self-hosted', bootstrap})` 要求预先给定根公钥、主人证书和配对秘密 | 网关为每个自建账号建立私有网络，把加入码分发给账号设备，再用账号批准加入 |
| 账号目录 | 官方客户端把 `relay.offers.v1` / `relay.join.v1` 存在 Chat Server 的 preferences；本仓库的 chat 服务尚未提供该路由 | 本网关先提供等价的账号级 REST 目录；官方桌面/手机的同账号免链接加入仍待 Chat Server preferences 路由 |
| 撤销 | 两个中转的 `DELETE /devices/{id}` 会断开现有会话并让旧凭证失效 | 网关把一次账号级撤销同时落到两个中转 |

**网关不是中转。** 设备直接连接嵌入的、未修改的上游中转处理 WebSocket 和 REST；网关只负责账号认证、目录、签发/批准和撤销。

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
  ws@8.21.1 jose@6.2.3 esbuild@0.28.1

node selfhost/device/build.mjs \
  --upstream /path/to/cindy-v0.1.150 \
  --deps /path/on/data/disk/aindy-device-deps/node_modules \
  --out /path/on/data/disk/aindy-device-dist
```

构建从固定提交 `49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815` 的 Git 对象读取 `device-link-protocol`、`device-link`、`device-link-relay`、`agent-net-protocol`、`device-link-sharing`、`agent-net-relay`，用 esbuild 生成：

- `gateway.mjs`：账号网关；
- `smoke.mjs`：仅用于本目录自测的驱动；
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

`selfhost/tests/device_preview.mjs` 是上述流程的可执行示例，同时是双设备、双账号冒烟。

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
- 驱动接触过的所有主机都是回环地址，`officialEndpointsContacted: false`。

测试输出只含状态、哈希和计数，不打印账号令牌、设备凭证、配对秘密或私钥。

## 已知边界

- **官方客户端的账号免链接加入尚未接通。** 上游客户端从 Chat Server 的 `relay.offers.v1` / `relay.join.v1` preferences 发现自建中转；本仓库的 chat 服务还没有该路由。当前预览提供等价 REST 目录，官方桌面/手机需要后续接入 preferences 路由或本网关。
- **中转主人密钥在网关进程内。** 见上文信任模型；这是为了先让账号级批准可用，不代表最终安全模型。
- **每账号一个 Device Link 中转。** 上游 Device Link 中转是单主人账号模型；跨账号共享仍走上游官方线路，本预览未实现，也不会把跨账号帧放进自建中转。
- **只有回环/前置代理。** 网关默认监听 `127.0.0.1`，没有 TLS、ACME、推送和媒体生产配置；对外发布需要操作者自行加反向代理并设置 `publicUrl`。
- **未验收真机界面。** 本次验证的是上游中转、上游 Agent-Net 客户端和真实 HTTP/WebSocket 数据面；桌面/手机界面、完整安装包和物理网络仍需单独验收。
- **未覆盖媒体/大文件与丢包重传。** Device Link 媒体、Agent-Net 附件和 `media-v2` 没有纳入本次冒烟；Agent-Net 数据报的完整性由 X25519 + AES-GCM 在接收端校验，但本次没有模拟丢包来观察上层重传。这两项需要各自的验收记录。
- **未实现账号删除或设备重新登记为 `revoked` 后恢复。** 撤销后需使用新的设备 ID，或由操作者清理该账号状态。

## 与验收项的关系

本目录对应功能矩阵中的 N01（设备注册、发现、授权与连接）和 N02（Agent-Net、文件与实时中转）的自建部分。它不修改 `selfhost/parity/features.tsv`，也不把 N01/N02 标成完整通过：真机界面、公网中转、文件传输和完整安装包仍未覆盖。
