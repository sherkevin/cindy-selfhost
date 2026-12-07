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

## 2026-12-07 · P0 独立验收第 1 轮（功能/审计判据通过；集成候选阻断）

- 验收对象：固定开发候选/集成候选 `ee7187d44e2ddc93314ee239bc4a07332f7e503a`；目标基础 `bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5`；目标主干 `selfhost`；工作分支 `sop/aindy-v28-d06-20261206`。
- D06-03 提交相对父提交只改 3 个文件（`test_d06_03_p0.py`、`UPSTREAM-AUTH.zh-CN.md` D06-03 节、本文件 D06-03 节），无业务代码改动。
- 实测通过（审计/适配器级）：`test_d06_03_p0` 1/1；当前 `auth_http.py` 正常入口适配器 harness 11 项全 PASS（providers/discovery/request-code/verify-code/me/refresh/logout/两账号隔离/缺失 bearer 401）；`test_desktop_qr_login` 6/6、`test_qr_login` 3/3、`device_sign_in_core` 6/6、`test_auth.ExpiryAndTransport` 3/3、`test_signup.PersonalSignup` 4/4；`prepare-edge.mjs` 生成清单/profile/Caddy 路由检查通过。
- 干净候选验证：从 `6db73e9c`（不含 D06-02 代码）提取源码并只加入 `ee7187d4` 的 `test_d06_03_p0.py`，P0 测试 1/1 PASS、端点生成断言 PASS；证明 D06-03 不依赖 D06-02 代码，干净候选可行。
- 未在本轮重跑：`upstream_auth_isolation.py`/`edge.py` 的真实 HTTPS/SMTP/Caddy、原版 SDK 双账号、Electron/图形客户端、P1 的两套 issuer/组织发现/切区/SSO。历史 `auth-isolation-20261201.json`（base `84ee8c08...` 不在当前仓库对象库）与 `edge-receipt.json` 作为既有已验收回执引用，边界已写入报告。
- **S1 集成阻断**：固定集成候选 `ee7187d4` 的祖先包含未验收的 D06-02 P0 代码 `13d0dd74` 及其验收报告 `94e91128`（D06-02 结论为 P0-01 未通过、clarification_candidate）。直接 push `ee7187d4` 到 `selfhost` 会把未验收的 D06-02 代码一并合入，违反“仅合入已验成果”。本轮未合入；远端 `selfhost` 仍为 `bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5`。
- 整改要求：准备只含 D06-03 已验证差异的干净候选（`ee7187d4` 的 3 个文件变更应用到 `bcf3f8d3`/`6db73e9c` 之上，不携带 `13d0dd74`/`94e91128`）；D06-02 的真实设备/HTTPS 证据仍由 D06-02 自身处理。
- S2（非阻塞）：D06-03 `PROGRESS.md` 称 `config/native-endpoint-profile.json` 与自建 profile 一致；当前仓库该文件实际为 `{"mode":"upstream"}`，`prepare-edge` 生成的是 `{"mode":"selfhost"}`；建议把文档改为“生成的自建 `native-endpoint-profile.json`”。
- 验收报告：`docs/tasks/D06/D06-03/ACCEPTANCE.md`。
- 本轮结果建议：`development_candidate`（退回开发/集成准备干净候选）；P0-01 功能/审计判据已通过，非 P0-01 代码缺陷。

## 2026-12-07 · 干净集成候选准备（响应 S1/S2）

- 响应独立验收 S1：从当前工作树移除未验收的 D06-02 P0 产品代码、测试及非任务文档变更；D06-02 的原始提交仍在 Git 历史中，D06-02 任务进展/验收文档作为历史证据保留，可在 D06-02 独立验收后恢复其代码。当前树的非任务差异只保留 D06-03 的 `selfhost/chat/test_d06_03_p0.py` 与 `selfhost/tests/UPSTREAM-AUTH.zh-CN.md` D06-03 审计节，不再包含 D06-02 产品代码。
- 响应独立验收 S2：此前“`selfhost/deploy/prepare-edge.mjs` 与 `config/native-endpoint-profile.json` 一致”的表述不准确。仓库内 `config/native-endpoint-profile.json` 仍是 upstream；自建 profile 是 `prepare-edge.mjs` 生成到输出目录的独立 `native-endpoint-profile.json`，其 `mode` 为 `selfhost`。以本句为准。
- 回归：`cd selfhost/chat && python3 -B -m unittest test_d06_03_p0 -v` 1/1 PASS；`node selfhost/deploy/prepare-edge.mjs --origin ... --region global` 生成清单/profile/Caddy 路由断言 PASS；`selfhost/chat/test_d06_03_p0.py` 语法检查通过。
- 当前候选：仅含 D06-03 已验证差异（测试/审计文档）与 6db73e9c 已有的任务文档；D06-02 产品代码不再进入本候选。等待独立验收确认后合入。

## 2026-12-07 · P0 独立验收第 2 轮（干净候选通过，准备合入）

- 复审对象：固定开发候选/集成候选 `d2a79edf466fc6c2b30caa199dff116729962825`；目标基础 `bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5`；目标主干 `selfhost`；工作分支 `sop/aindy-v28-d06-20261206`。
- 最终树核验：相对目标基础 14 个文件、`+1134`；只含任务文档、`selfhost/chat/test_d06_03_p0.py` 与 `UPSTREAM-AUTH.zh-CN.md` D06-03 审计节；`selfhost/chat/desktop_qr_login.py`、`desktopQrLogin.ts`、`device-sign-in*` 等 D06-02 产品代码在 `d2a79edf` 中均不存在；`auth.py`/`store.py`/`server.py`/`auth_http.py`/`prepare-edge.mjs` 相对目标基础无改动。
- S1/S2：S1 已整改（最终树移除未验收的 D06-02 产品代码；历史保留但不再进入候选树）；S2 已整改（`PROGRESS` 已区分仓库 upstream profile 与 `prepare-edge` 生成的自建 selfhost profile）。
- 复审实测：`test_d06_03_p0` 1/1 PASS；干净候选 `auth_http.py` 正常入口适配器 harness 11 项全 PASS；`prepare-edge.mjs` 清单/profile/Caddy 路由断言 PASS；`test_qr_login` 3/3、`test_auth.ExpiryAndTransport` 3/3、`test_signup.PersonalSignup` 4/4 PASS；`git diff --check`、测试语法和凭据扫描通过。
- 历史回执边界同第 1 轮：`auth-isolation-20261201.json`（base 84ee8c08 不在当前仓库对象库）与 `edge-receipt.json` 作为既有已验收机器回执引用；真实 HTTPS 未在当前候选重跑。
- 结论：P0-01 审计/适配器判据通过，未发现 D06-03 自身 S0/S1 代码缺陷；干净集成候选可用，准备按授权合入 `selfhost`。实际合入 SHA 与远端核实见第 3 轮记录。

## 2026-12-07 · 合入尝试：受保护 git 等待集成审批（保持待验收）

- 尝试按控制器授权推送 `d2a79edf466fc6c2b30caa199dff116729962825` 到 `selfhost`；受保护 git 拒绝：`protected git: integration approval not recorded; keep review pending`，未发生合入。
- 远端 `selfhost` 仍为 `bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5`；无合入提交 SHA。
- 当前状态：P0-01 复审通过，但正式合入等待集成审批；按 SOP 保持 `review`（待验收），不绕过审批。
