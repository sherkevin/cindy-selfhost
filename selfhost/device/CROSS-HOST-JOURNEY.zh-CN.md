# 一个自建账号的两台设备

账号主人在服务器 S 管理网关和两个中转。设备 A、B 分别在本机运行一个 worker，只向私有 HTTPS 地址主动连接。Device Link 传递消息和文件读取请求，Agent-Net 传递加密数据报。操作员 O 有独立配对身份，可留在 S 上办理只读文件业务。

## 1. 在 S 建立服务

准备固定版源码、构建依赖、可运行 Chat 服务的 Python 和三个设备可达的私有 HTTPS 地址。示例使用 gateway、link、net 三个内部域名。把域名、证书和路径替换为本环境的值。使用现有预览数据时保留整个工作目录；首次部署才创建新目录。

```sh
umask 077
WORK=/absolute/path/to/device-stack
mkdir -p "$WORK"
node selfhost/device/preview.mjs build --upstream /path/to/cindy-v0.1.150 \
  --deps /path/to/node_modules --out "$WORK/dist"
```

首次配对之前，在 `$WORK/relay-endpoints.json` 保存中转的 HTTPS 地址。如已有此文件先核对现值。保持 URL 稳定，设备已经配对后会缓存它们。

```json
{
  "relay": "https://link.aindy.internal",
  "agentNet": "https://net.aindy.internal"
}
```

```sh
node selfhost/device/preview.mjs up --work "$WORK" --python /path/to/venv/bin/python --accounts "Alpha Owner"
node selfhost/device/preview.mjs status --work "$WORK"
cat "$WORK/ports.json"
```

`up` 只在 S 回环监听，自动把上述两个地址写入网关配置并在新设备注册时发布。它每次重建 `gateway.config.json`。省略端点文件即可沿用既有纯回环模式，在另一台设备上回环地址指向那台设备本身。已配对设备若原来使用回环，可保持原模式；变更接入方式需单独安排，勿删除状态或盲目重新签发。

将已有私有 TLS 代理的三个入口分别转发到 `ports.json` 的 `gateway`、`relay`、`agentNet` 端口。Chat 的端口保持回环监听。设备如需在同一私有 HTTPS 入口登录，由该入口将 /api/auth/* 转发到 Chat；已有可用的私有账号登录入口也可继续使用。三个入口都须支持 HTTP，两个中转还须支持 WebSocket 升级。下面是使用已有 Caddy 服务时的站点示例。在环境中填入私有接口 IP、内部 DNS 名、端口数字和相应证书；一个覆盖三个名称的证书可共用。

```caddyfile
(private-device-tls) {
    bind <S的私有IP>
    tls /path/to/fullchain.pem /path/to/private-key.pem
}
gateway.aindy.internal {
    import private-device-tls
    reverse_proxy /api/auth/* 127.0.0.1:<chat端口>
    reverse_proxy 127.0.0.1:<gateway端口>
}
link.aindy.internal {
    import private-device-tls
    reverse_proxy 127.0.0.1:<relay端口>
}
net.aindy.internal {
    import private-device-tls
    reverse_proxy 127.0.0.1:<agentNet端口>
}
```

仅在已有授权的私网开放这些入口。设备须信任服务端证书；使用自己的证书颁发机构时，在启动 Node 前设置 `NODE_EXTRA_CA_CERTS=/path/to/private-ca.pem`。端口被占用时先排查占用者，保留 `ports.json`、账号数据库及 `gateway-state`。切勿把工作目录中的凭据、服务器证书私钥或签发种子复制到设备。

## 2. 准备并批准 A、B 和操作员 O

新建的 preview 账号先在 S 绑定主人的邮箱。先按[账号配置说明](../chat/AUTH.md)配置 SMTP 服务，再以相同环境启动 Chat。把上一步 `up` 输出的 actorId 和主人的邮箱代入以下命令；已有邮箱绑定的账号可直接登录。

```sh
/path/to/venv/bin/python selfhost/chat/server.py --db "$WORK/preview.sqlite" bind-email "$ACTOR_ID" "$OWNER_EMAIL"
```

把 S 构建的 `dist/worker.mjs` 和 `dist/file-cli.mjs` 放入各机自己的 `$LOCAL/dist`。可对照 S 的 `dist/build.json` 核对两个文件的 SHA-256。各机按同账号的已有登录流程取得自己的设备访问令牌，在私有目录以 0600 存为 `$LOCAL/device.token`。登录设备 ID 必须与 worker 配置一致。账号和设备登录凭据的到期、轮换和退出见 [账号登录操作](../chat/AUTH.md)。令牌轮换后更新该机令牌文件，以同一配置重启 worker。服务器的 `preview token` 导出的是整个预览账号的 bootstrap 令牌，只适合受信任的同机合成验收；应保留在 S。

在每台设备先设置下面的变量；A 和 B 的 `DEVICE_ID` 分别用 `cross-alpha`、`cross-beta`。O 在 S 上用 `cross-operator`、自己的 `LOCAL`、令牌和状态目录重复相同步骤。各机 PATH 须有 Node 20 或更新版本。

```sh
umask 077
LOCAL=/absolute/path/to/this-device
DEVICE_ID=cross-alpha
GW=https://gateway.aindy.internal
mkdir -p "$LOCAL/workers" "$LOCAL/files/notes" "$LOCAL/received"
# 确认 $LOCAL/device.token 和 $LOCAL/dist 的两个构建产物已就位。
node --input-type=module - "$LOCAL" "$DEVICE_ID" "$GW" <<'JS'
import fs from 'node:fs';
import path from 'node:path';
const [local, deviceId, gatewayUrl] = process.argv.slice(2);
const config = {
  gatewayUrl, deviceId, deviceName: deviceId, platform: process.platform,
  tokenFile: path.join(local, 'device.token'), stateDir: path.join(local, 'workers', deviceId),
  agentNet: true,
  fileService: { workdir: path.join(local, 'files'), receiveDir: path.join(local, 'received'),
    maxPreviewBytes: 65536, maxTransferBytes: 1048576, chunkBytes: 16384, originalRpc: true }
};
fs.writeFileSync(path.join(local, 'workers', deviceId + '.json'), JSON.stringify(config, null, 2), {flag:'wx',mode:0o600});
JS
node "$LOCAL/dist/worker.mjs" --config "$LOCAL/workers/$DEVICE_ID.json"
```

`wx` 保留已有配置；后续重启只运行最后一行。每个 worker 在前台输出 `pending`，含两个加入请求的 ID。在 S 的另一终端列出待批准设备，交叉核对各端的 deviceId 和两个 requestId，再对一致项执行批准。

```sh
node selfhost/device/preview.mjs pair --work "$WORK" --account 0
for id in cross-alpha cross-beta cross-operator; do
  node selfhost/device/preview.mjs approve --work "$WORK" --device "$id" --account 0
done
```

三个 worker 都应得到 `worker-ready` 和两个通道的 `ready`。A、B 可在本机另一终端核对身份。O 完成配对后，在自己的 worker 输入 `{"type":"stop"}` 以释放该设备的中转连接；运行文件会话时由 O 的 file CLI 独占它。

```sh
node "$LOCAL/dist/file-cli.mjs" identity --work "$LOCAL" --controller "$DEVICE_ID" --json
```

两端结果的 `account.actorId`、Device Link 的 `relayId` / `ownerPublicKey` 和 Agent-Net 的 `networkId` / `rootPublicKey` 应相同，每端均应有自己的 `controller`、`authorization: active` 和 `matches: true`。此输出可以共享；完整 worker 状态和令牌文件只留在各机。

## 3. 双向业务、断线和恢复

A 在运行中的 worker 标准输入各发一行，B 的输出应出现对应的来源、ID 和文本。

```jsonl
{"type":"send","to":"cross-beta","text":"A to B","id":"dl-a-b"}
{"type":"send-agent","to":"cross-beta","text":"A to B","id":"an-a-b"}
```

B 换用 `to:"cross-alpha"` 并使用新的 ID 发回两条。Device Link 产生 `received`，Agent-Net 产生 `agent-received`。

| 操作 | 预期及恢复方式 |
| --- | --- |
| 在 B 输入 `{"type":"stop"}`，A 再向 B 发送 | Device Link 报 `DEVICE_OFFLINE`；O 执行 `targets` 可见 B 仍获批准，`online:false`。A 的文件可继续读取。 |
| 在 B 重新运行相同 worker 启动命令 | `registered` 带 `resumed:true`，两端可再次互发。保留原有 stateDir。 |
| S 执行 `preview.mjs down --work "$WORK"`，再执行原来的 `up` | 私有代理保持运行。等 A 和 B 分别重新报告 device-link 与 agent-net 两项 ready，再双向收发；文件目录在线只表明 Device Link 已恢复。对照重启前的网络 ID 和公钥。 |
| 某个中转不能连接 | 用 `status` 检查 S 进程，对照私有 DNS、证书信任、WebSocket 升级及两条代理上游端口，修复后等自动重连。 |
| 身份命令报告 `AUTHORIZATION_ACCOUNT_MISMATCH` 或 `CONTROLLER_NOT_AUTHORIZED` | 核对本机登录账号、deviceId、批准目录及配对状态。操作员只批准能与设备核对的申请。 |

## 4. 撤销 B 并继续从 A 读取

在 A 的 `files/notes` 下准备一个允许分享的合成文件 `readme.txt`，记下其 SHA-256。在 S 运行：

```sh
node selfhost/device/preview.mjs revoke --work "$WORK" --device cross-beta --account 0
```

回执应包含 `relayRevoked:true`、`agentRevoked:true`，B 的连接以 4410 关闭。O 用自己的 `$LOCAL` 继续运行：

```sh
node "$LOCAL/dist/file-cli.mjs" targets --work "$LOCAL" --controller cross-operator
node "$LOCAL/dist/file-cli.mjs" list --work "$LOCAL" --controller cross-operator --to cross-alpha --path notes
node "$LOCAL/dist/file-cli.mjs" download --work "$LOCAL" --controller cross-operator \
  --to cross-alpha --path notes/readme.txt --dest cross/readme.txt --expect-sha256 "$EXPECTED_SHA256"
node "$LOCAL/dist/file-cli.mjs" verify --work "$LOCAL" --path "$LOCAL/received/cross/readme.txt" \
  --expect-sha256 "$EXPECTED_SHA256"
```

令 `EXPECTED_SHA256` 等于 A 提供的文件摘要。B 从账号设备列表中消失，A 下载的字节与预期摘要一致。设备撤销作用于两个中转的成员身份；Chat 登录会话按其独立的退出流程处理。该预览按账号管理批准和撤销，供同一信任范围的设备使用。

## 可复核范围

```sh
/path/to/venv/bin/python selfhost/tests/device_preview_crosshost.py \
  --upstream /path/to/cindy-v0.1.150 --deps /path/to/node_modules --work /path/to/new-results
```

需要系统命令 `openssl`，使用一个全新的结果目录。测试为每台合成设备单独生成绑定 deviceId 的登录会话；邮件投递和用户登录由账号模块单独验证。测试在 Linux 回环建立三个使用临时证书的 TLS 代理，经过真实网关和两个上游中转，检查双端身份、双向数据、重启、撤销和文件校验。摘要在 `evidence.json`，含各代理成功连接数；私有测试密钥和令牌仅留在该目录。既有同机原版文件协议和两账号隔离记录见[设备预览说明](README.zh-CN.md)。

物理双机、真实私网 DNS / TLS 代理部署、NAT、防火墙、长期断网、原生客户端及 Windows/macOS 仍需各自验收。安全下载落盘目前限支持该机制的 Linux 文件系统。固定端口预览实例支持一个会注册设备的活动账号，其他活动账号需要独立实例。
