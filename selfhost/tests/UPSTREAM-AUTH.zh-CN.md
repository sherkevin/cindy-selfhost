# 用 Cindy 原版 SDK 验收自建邮箱登录

2026-11-30，Cindy v0.1.150 的 `CindyAuthClient` 和 `discoverEmailLogin` 在 Node 中连接本仓认证服务与群聊服务，验证了预先登记的个人账号从邮箱发现到退出的流程。测试生成随机的 `example.invalid` 身份，将邮件实际投到本机 SMTP 收件服务，由收件端解析一次性验证码；认证与群聊 API 均经过开启证书校验的 HTTPS。[上游客户端](https://github.com/makecindy/cindy/blob/v0.1.150/packages/auth-client/src/client.ts) · [上游邮箱发现逻辑](https://github.com/makecindy/cindy/blob/v0.1.150/packages/auth-client/src/emailLoginDiscovery.ts)

| 操作 | 已观察到的结果 |
| --- | --- |
| 查询可用登录方式 | 客户端按上游响应校验规则确认当前区域开通邮箱登录。 |
| 输入测试地址 | 组织发现返回预期的 `ORG_SSO_NOT_FOUND`，上游客户端随后找到个人邮箱登录方式。 |
| 接收并提交验证码 | 只有本机测试 SMTP 收到邮件。上游 `verifyCode` 读取并验证服务响应，返回个人成员身份与令牌；`getMe` 读到同一成员。 |
| 进入群聊 | 新发的访问令牌可读取 `/v1/me`，返回真人成员身份。 |
| 刷新 | 上游 `refresh` 成功解析服务响应，拿到新的刷新令牌。新访问令牌在群聊里对应原来的成员。 |
| 退出 | 退出后原版 SDK 调用 `getMe` 与 `refresh` 均收到 401，使用刚退出的访问令牌读取群聊 `/v1/me` 也收到 401。 |

这次共发出 10 次认证 API 请求和 3 次群聊 API 请求。组织查询的 404 以及退出后的 401 均属于预期结果。测试临时建库，通过服务自身的 `init-email` 登记身份。收取的验证码只通过私有子进程管道进入测试程序；输出仅含 HTTP 方法、路径、状态码和通过项。

## 复现

在 fork 根目录的 Python 虚拟环境中执行。需要 Node.js、OpenSSL 和 esbuild。正常安装上游 pnpm 依赖后，脚本从 `packages/auth-client/node_modules/zod` 读取锁定版本 Zod。如只需运行本项测试，可向临时位置安装 `zod@4.3.6`，用 `--zod /path/to/node_modules/zod` 指定。可执行文件路径可通过 `--openssl` 和 `--esbuild` 指定。

```sh
python -m pip install -r selfhost/chat/requirements.txt aiosmtpd==1.4.6
python selfhost/tests/upstream_auth.py --upstream .
```

脚本确认当前 Git 历史包含 [v0.1.150 发布提交](https://github.com/makecindy/cindy/tree/49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815)，并对工作树中的客户端、响应校验类型、邮箱发现与邮箱校验四份真实源码逐一核对上游 Git blob。构建使用上游锁定的 Zod 4.3.6。实测工具版本为 Node.js 24.13.0、esbuild 0.25.12、Python 3.12.4、aiohttp 3.14.5、PyJWT 2.15.1、aiosmtpd 1.4.6 和 OpenSSL 3.2.1。

本次证据限于预登记个人邮箱身份及复用该身份访问群聊。手机与桌面完整图形登录流程、公共邮箱实际送达、新用户开放注册、企业 SSO、手机号登录、第三方社交登录和账号找回需另行验收。

## 2026-12-01：双账号登录、刷新、退出与群数据隔离（A02）

固定 v0.1.150 原版认证 SDK，以独立 desktop/mobile 客户端身份通过真实回环 SMTP、HTTPS 和 SQLite 验证两个预登记测试账号。在两个独立群各写入一条消息，双向验证群列表、历史、快照、成员和发言权限；刷新令牌后重复隔离检查；退出第一账号后第二账号仍可读写自己的会话及刷新；随后退出第二账号并验证撤权。两封邮件、52 次 HTTPS 请求（26 次 200、9 次预期 401、17 次预期 403）全部符合断言。同期原单账号 SDK 回归通过，后端鉴权测试 7/7 通过。

[双账号可复跑测试](upstream_auth_isolation.py) · [机器可读验收](auth-isolation-20261201.json)。依赖与原认证测试一致，命令为 `python selfhost/tests/upstream_auth_isolation.py --upstream <固定源码> --esbuild <esbuild路径> --zod <Zod 4.3.6目录>`。此证据满足 A02 原协议验收标准，不等于真实图形客户端、公共邮件、企业 SSO 或生产账号通过。

## 2026-12-07：D06-03 P0 统一账号/端点/凭据边界审计

D06-03 P0 不重建账号系统。本次审计将既有 A02 双账号原版 SDK 证据（`auth-isolation-20261201.json`）作为登录、刷新、退出和账号数据隔离的主证据，并补一份当前代码的快速状态级回归：

- `selfhost/chat/test_d06_03_p0.py`：两个预登记账号分别走真实邮箱验证码状态机登录，断言身份不同；两个群各自可见、跨账号成员检查返回 `403 NOT_MEMBER`；刷新轮换后旧 access/refresh 失效且第二账号不受影响；退出第一账号后第一账号 access/refresh 失效，第二账号仍可认证。
- 端点配置由 `selfhost/deploy/prepare-edge.mjs` 生成核对：Global 清单的 `authApiBaseUrl` 为 `https://<edge>/global/auth`，`chatApiBaseUrl` 为 edge 根地址，原生 profile 为 `selfhost`；`selfhost/tests/edge_manifest.mjs`/`edge.py` 既有回执还断言 `/cn/endpoint.json` 返回 404、原版 SDK 的 auth 请求实际落在 `/global/auth/...`。
- 既有 `edge-receipt.json` 记录原版 SDK 的 providers、discovery、验证码、`/api/me`、chat `/v1/me`、refresh 和 logout 请求；`/api/me` 与 refresh 在退出后返回 401。
- 本次未重跑需要 aiohttp/aiosmtpd/Caddy/esbuild/zod 的完整 HTTPS 双账号与边缘测试；上述历史机器证据继续引用，不把状态级测试替代为真实 HTTPS/图形客户端证据。P1 的两套 issuer、组织发现、切区和 SSO 仍未验证，A04 不因本 P0 审计标记整体完成。
