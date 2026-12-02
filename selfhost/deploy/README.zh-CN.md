# 用一台自有服务器提供 HTTPS 入口

本机想先直接体验已有后端时，用[预览快速启动](../docs/PREVIEW-QUICKSTART.zh-CN.md)：它只监听回环地址，使用独立的数据目录，提供 `init`、`start`、`status`、`smoke`、`stop` 和 `logs`。默认的测试模式启动一个用配对码登录、明确标注为后备的最小浏览器界面；`init --real` 额外用现有 supervisor/runner CLI 配置项目、多个命名真实伙伴和各自的项目 runner 授权。模型路由使用凭证引用 `model_env=inherit`，启动/重启时从父进程环境继承 `ANTHROPIC_*`，不复制、不落盘任何真实网关值；缺少时 fail-closed。runner/models 的引用支持合并前不运行真实网关任务。两种模式都不是原版 renderer；原版构建前置条件见快速启动第 7 节。

一台只有出站网络的 VIP 或 Windows 电脑可以主动从公网入口领任务，不用开放自己的入站端口。公网入口需要能够被这些电脑访问。可以用 IP 地址。证书必须包含该 IP，客户端必须信任签发者。使用域名时，证书须与域名匹配。

```mermaid
flowchart LR
  App[自建配置的桌面或移动客户端] -->|HTTPS 与长连接| Edge[用户的公网服务器 · Caddy]
  Win[Windows 执行机] -->|主动取单和交回结果| Edge
  VIP[内网 VIP · Codex 和 Claude Code] -->|主动取单和交回结果| Edge
  Chat[群外的标准 MCP 客户端] -->|可选 · 单独授权| Edge
  Edge -->|本机接口| Core[自建登录、消息和任务队列]
  Edge -->|可选| MCP[群外管理服务]
  Core --> DB[(项目磁盘上的数据库)]
```

## 准备一个区域

在项目磁盘上安装 Node、Python 和 Caddy。先按[群服务说明](../README.md)在本机启动聊天服务并配置自有 SMTP。这里选 Global，群服务使用 `OPEN_CINDY_AUTH_REGION=global`。按[原生配置说明](../docs/NATIVE-PROFILE.zh-CN.md)准备单独的构建副本。自建入口所用证书、私钥和 SQLite 文件应放在网站静态目录以外。

以下命令在 fork 根目录执行，使用操作方自己的证书和地址。示例 IP 是文档保留地址。替换后再运行。

```sh
node selfhost/deploy/prepare-edge.mjs --origin https://203.0.113.10:8443 \
  --region global --out ./owned-edge --chat-port 3018
cd owned-edge
export CINDY_EDGE_CERT_FILE=/path/to/fullchain.pem
export CINDY_EDGE_KEY_FILE=/path/to/private-key.pem
caddy validate --config Caddyfile
caddy run --config Caddyfile
```

默认只监听本机。生成目录必须尚未存在。程序写入 Caddyfile、区域清单及原生构建所需的来源配置。计划对外提供服务时，由运维方在生成命令显式指定 `--bind` 和该服务器实际监听的接口 IP，并配置相应网络入口。本项目的验收始终使用回环地址。

- 在**专用客户端构建副本**中把生成的 `native-endpoint-profile.json` 放到 `config/`。把 `public/endpoint.json` 作为 `config/endpoint.global.json`，CN 使用 `config/endpoint.json`。在线清单在 `/<region>/endpoint.json`。此部署只服务所选区域，另一地区的清单返回 404。
- 个人登录路径在 `/<region>/auth/api/…`。兼容已有 Web Host 的 `/api/auth/…` 也连到同一个身份服务。原版客户端通过 `/v1/…` 收发群消息。已授权的执行机和群外账号走各自的 `/selfhost/v1/…` 路径。所有读写仍由后端核验凭据。
- 自有邀请站启用后，生成入口时加 `--share`。同时配置群服务的分享密钥和同一 HTTPS 来源，见[邀请配置](../chat/INVITATIONS.zh-CN.md)。要给群外 MCP 客户端提供入口，加 `--mcp-port 3019` 并在同主机启动[带 OAuth 的管理服务](../supervisor-mcp/REMOTE.zh-CN.md)。其 resource 必须等于此来源下的 `/mcp`，身份服务要从客户端可达。
- Caddy 仅静态提供一份清单。完整原版 Web 群聊的 Host 仍按其原有配对流程单独运行。[原版网页群聊配置](../docs/WEB-GROUPS.zh-CN.md)
- 邮件请求与错误尝试由身份服务限流。反向代理后，当前后端的 IP 配额按代理连接共同计算。多人公网部署需要按预期使用量另验。双区域用户目录、自动发证、证书续期和对公网 ChatGPT 工作区的实际接入均需独立验证。

## 复跑

在 Windows 上使用 Caddy v2.11.9 官方压缩包，SHA-256 为 `ad93112d335ee687100c4c9f11bced16ca590377976b7fe7883882b9e797e472`。测试生成包含 IP 的短期证书，只在测试进程显式信任。Caddy 使用临时配置，聊天服务监听另一回环端口。真实原生清单解析器只向这个入口请求一次就读到了自建地址。原版身份客户端收取测试 SMTP 邮件，登录、刷新并退出。原版移动聊天及订阅模块通过真实 HTTPS/WSS 完成 14 次成功 HTTP 调用、点名、重复写入及表情事件。另一区域、私钥路径、未启用的分享与 MCP 均返回 404。这个测试未向公网开放任何服务。[观察记录](../tests/edge-receipt.json)

安装群服务和原版互通测试的依赖，随后从仓库根目录执行。esbuild、OpenSSL、Caddy 可通过参数指定程序路径，`--zod` 可指定上游固定版本 zod@4.3.6 的目录。

```sh
python selfhost/tests/edge.py --caddy caddy --esbuild esbuild --openssl openssl
```

[开源 Caddy 发行版](https://github.com/caddyserver/caddy/releases/tag/v2.11.9) · [Caddy 官方反向代理文档](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy)
