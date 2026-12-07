# D06-03 · 区域、版本和组织 SSO · 完成情况

## 2026-12-04 · 迁移摘要

- 历史状态为待澄清。尚无完整验收记录。
- 待必要条件核实后再评估，前置清空不自动开工。
- 没有未完成的直接前置任务。
- 沿用[原始需求与验收标准](PRD.md)，局部验证不改变完整验收条件。


## 2026-12-04 · 批量需求澄清

- 确认统一自有账号优先，区域/版本切换及企业 SSO 是后续必做而非删除。现无完整验收；先核现有账号基础并按优先级执行，状态转待开发。
- 后续功能仍须实施，优先级不是需求取消；阶段验收不等于整项完成。原验收标准及历史保留。
- 当前状态：待开发，未宣称开发已经启动或验收通过。


## 2026-12-06 · V2.8 迁移检查点（非生产）

- 原状态：待开发；迁移候选状态：P0 待开发。
- 原 PRD/进展/验收固定来源均保留。
- 当前前置：无。
- 旧 Git 进展保留为证据检查点；新版完成情况迁移为唯一在线文档，生产启用前由控制器完成同步验收。

## 2026-12-07 · P0 统一账号/登录退出/端点/凭据边界审计

- 状态：P0 既有实现审计与当前代码自测完成，申请验收；未宣称 P1 已开始，也未宣称整个 A04 完成。
- 范围：只审计统一自有账号、正常入口登录/退出、单一自建版本的端点配置，以及不同账号的凭据/数据边界；两套 issuer、组织发现、区域/版本切换和企业 SSO 留在 P1。
- 代码审计：
  - `selfhost/chat/auth.py`：一个邮箱对应一个 human actor；验证码登录签发按设备绑定的 access/refresh 会话；`access` 只认已签发且未过期的 token 摘要；`refresh` 轮换旧凭据；`logout` 只删除该会话。
  - `selfhost/chat/auth_http.py` / `selfhost/chat/server.py`：正常入口的 providers、discovery、email request/verify、`/api/me`、refresh、logout 都走同一身份服务；聊天 `/v1/me` 复验同一 bearer。
  - `selfhost/chat/store.py`：业务操作按 actor 和 room membership 检查；另一个账号不是房间成员时返回 `403 NOT_MEMBER`。
  - `selfhost/deploy/prepare-edge.mjs` 与 `config/native-endpoint-profile.json`：自建构建的 `authApiBaseUrl`、`chatApiBaseUrl`、region 与 `selfhost` profile 一致；P1 的双区域切换不提前启用。
- 既有权威证据（保留、不重做）：
  - `selfhost/tests/auth-isolation-20261201.json` / [双账号认证验收](../../../../selfhost/tests/UPSTREAM-AUTH.zh-CN.md)：v0.1.150 原版 SDK、两个 desktop/mobile 客户端、两封真实回环 SMTP 邮件、真实 HTTPS/SQLite，52 次请求（26×200、9×预期 401、17×预期 403）；验证登录、刷新、退出后旧凭据失效，群列表/历史/快照/成员/发言跨账号拒绝，退出第一账号不影响第二账号。
  - `selfhost/tests/edge-receipt.json` / `selfhost/tests/edge.py` / `edge_manifest.mjs`：Global 端点清单 `authApiBaseUrl` 为 `https://<edge>/global/auth`、`chatApiBaseUrl` 为 edge 根地址，原版 SDK 的 auth 请求实际落在 `/global/auth/...`，`/cn/endpoint.json` 在单区部署返回 404；退出后 `/api/me` 与 refresh 返回 401。
  - `selfhost/tests/UPSTREAM-AUTH.zh-CN.md` 的 D06-03 P0 审计节记录了本轮复用边界。
- 本轮当前代码自测：
  - `cd selfhost/chat && python3 -B -m unittest test_d06_03_p0 -v`：1/1 PASS。两个预登记账号真实走邮箱验证码状态机登录，身份不同；各自群隔离，跨账号成员检查 `403 NOT_MEMBER`；刷新轮换后旧 access/refresh 失效且第二账号不受影响；退出第一账号后第一账号 access/refresh 失效，第二账号仍可认证。
  - `test_auth.ExpiryAndTransport` 3/3 PASS、`test_signup.PersonalSignup` 4/4 PASS（当前轻量环境用最小 aiohttp import 桩运行真实状态逻辑；不是完整 HTTP 套件）。
  - `node selfhost/deploy/prepare-edge.mjs --origin https://127.0.0.1:8443 --out <tmp> --chat-port 3018 --region global`：生成并通过断言 `authApiBaseUrl=https://127.0.0.1:8443/global/auth`、`chatApiBaseUrl=https://127.0.0.1:8443`、`native-endpoint-profile.mode=selfhost`，Caddyfile 含 `/global/auth/api/auth/*`、`/global/auth/api/me`、`/v1/*` 与 `/api/auth/*` 路由。
- 未执行/不外推：本轮没有 aiohttp/aiosmtpd/Caddy/esbuild/zod 等依赖，未重跑 A02 的真实 HTTPS 双账号脚本，也没有真实图形客户端、公共邮件、两套 issuer、组织发现、切区或企业 SSO 证据；A04 的 P1 验收保留。P0 的真实 HTTPS 主证据沿用上述已验收机器回执。
- 结论：P0-01 的统一账号、登录退出、版本/端点配置及不同账号凭据边界已有实现与可复核证据；本阶段可提交 review_candidate，等待独立验收和正式合入。P1/P2 不自动晋升。
