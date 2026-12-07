# D06-03 · 区域、版本和组织 SSO · 独立验收报告

## 1. 本轮信息

| 项目 | 值 |
| --- | --- |
| 验收阶段 | P0（P0/P1/P2 中的 P0） |
| 验收轮次 | 第 1 轮（首次验收） |
| 验收日期 | 2026-12-07 |
| 开发候选 | `ee7187d44e2ddc93314ee239bc4a07332f7e503a` |
| 集成候选 | `ee7187d44e2ddc93314ee239bc4a07332f7e503a`（控制器固定；该提交的父提交为 D06-02 验收报告 `94e91128`） |
| 目标基础提交 | `bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5` |
| 目标主干 | `selfhost` |
| 工作分支 | `sop/aindy-v28-d06-20261206` |
| 本轮结论 | **P0-01 功能/审计判据通过；但固定集成候选包含未验收的 D06-02 代码，不能合入；需准备干净候选** |
| 合入情况 | **未合入**；远端 `selfhost` 仍为 `bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5` |

固定对象核验：

- `git rev-parse HEAD` = `ee7187d44e2ddc93314ee239bc4a07332f7e503a`；工作树干净。
- `git ls-remote origin refs/heads/sop/aindy-v28-d06-20261206` = `ee7187d44e2ddc93314ee239bc4a07332f7e503a`。
- `git ls-remote origin refs/heads/selfhost` = `bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5`（目标基础，未推进）。
- D06-03 提交相对父提交 `94e91128` 只改 3 个文件：`docs/tasks/D06/D06-03/PROGRESS.md`、`selfhost/chat/test_d06_03_p0.py`、`selfhost/tests/UPSTREAM-AUTH.zh-CN.md`，共 `+140`；**不包含业务代码改动**。
- 但 `ee7187d4` 相对目标基础 `bcf3f8d3` 的集成差异为 53 个文件、`+3988/-57`，其中包含 D06-02 的代码提交 `13d0dd74` 及其验收报告 `94e91128`。`13d0dd74` 是未验收的 D06-02 P0 代码；`94e91128` 的 D06-02 验收结论是“P0-01 未通过；clarification_candidate”。这是本轮的主要阻断，详见第 5 节。

## 2. 验收依据

- PRD P0-01：`统一自有账号、登录退出、版本配置、权限隔离。`
- PRD P0 验收标准：`测试账号从正常入口登录、退出，验证端点及不同账号凭据边界。使用原规定获准测试环境，留存实际证据及必要的低阶段回归；核实正式合入后才计本级完成。`
- 原矩阵 A04 完整判据：`发现组织、切区、退出，验证端点及原区域凭据边界`。本轮只验 P0；P1（两套真实 issuer、组织发现、切区、企业 SSO）不在本轮范围，未启动、不计达成。
- 2026-12-04 用户确认：P0 优先复用统一自有账号体系，统一身份服务、登录退出、版本配置与权限边界；核查已有实现和账号基础，避免重建账号系统；P1 保留后续。
- PRD P0 待澄清事项：`沿用原已确认范围；无新增未决事项。常规技术核实由工程师负责；必要外部条件失效则按 SOP 退回澄清。`

## 3. 验收环境与限制

本轮工作区为 `/media/data3/dengkw/projects/cindy-selfhost-work/pi-v28/D06/qa`。代码树除 `.git` 和本任务文档目录外只读；本报告只修改本任务文档目录。

实测环境（可复核）：

- Python `3.10.12`；无 `aiohttp`、无 `aiosmtpd`、无 `pip`。
- Node `v24.22.1`；无 `zod`、无 `esbuild`、无 `node_modules`、无 `playwright`。
- 无 `caddy`；`openssl 3.0.2` 可用。
- 无 Electron；`chromium-browser` 只是 snap 启动脚本，容器内没有 snapd/Chromium 可执行文件；无 Firefox。
- 无外网（`getent hosts pypi.org` 无结果；`npm` 报 `EAI_AGAIN`）。

因此本轮**不能**重跑：

- `selfhost/tests/upstream_auth_isolation.py`（需要 aiohttp、aiosmtpd、esbuild、zod、真实回环 HTTPS/SMTP）；
- `selfhost/tests/edge.py`（需要 aiohttp、aiosmtpd、Caddy、esbuild、zod）；
- 原版 SDK 的真实 HTTPS 双账号/端点测试；
- Electron 桌面端或真实图形客户端。

本轮采用两层证据：

1. **当前代码的独立快速验证**：状态机测试、当前 `auth_http.py` 路由/适配器级正常入口检查、`prepare-edge.mjs` 生成检查；
2. **历史已验收机器回执**：`auth-isolation-20261201.json`、`edge-receipt.json` 与 `UPSTREAM-AUTH.zh-CN.md`。这些回执是既有 A02/边缘测试的已验收证据，本轮只核对内容与当前代码的对应关系，不把它们说成本轮重跑。

历史回执的边界：`auth-isolation-20261201.json` 记录的 base 为 `84ee8c08...`，该提交不在当前仓库对象库中（当前可见历史从 `bcf3f8d3` 开始），无法从当前 Git 历史逐行复核当时源码；本轮只能核对回执内容、复跑脚本和当前未改动路径的行为。D06-03 提交没有改 `auth.py`/`store.py`/`server.py`；D06-02 只改了 `auth_http.py` 的 3 行新增路由安装，既有 `handle` 路径与路由不变。

## 4. 实际执行与逐项结果

### 4.1 P0-01 逐项判据

| 判据 | 实际执行 | 结果 |
| --- | --- | --- |
| 统一自有账号 | `test_d06_03_p0`：两个预登记账号走真实邮箱验证码状态机登录，actor/membership 不同；适配器 harness 再走 `providers`/`discovery`/`request-code`/`verify-code`/`/api/me`；历史 `auth-isolation` 回执为原版 SDK 双账号证据 | 通过（审计级） |
| 正常入口登录、退出 | 当前 `auth_http.py` 的 `install_auth` 真实 handler 经临时适配器 harness 验证：两账号正常入口登录；`/api/me` 返回各自身份；refresh 轮换；旧 access/refresh 401；logout 后 access/refresh 401；第二账号不受影响；缺 bearer 401。历史 `auth-isolation` 回执记录真实 HTTPS/SMTP 的正常入口 | 通过（当前适配器级 + 历史已验收回执；真实 HTTPS 未在当前候选重跑） |
| 版本配置 | `prepare-edge.mjs --region global` 生成 `authApiBaseUrl=https://127.0.0.1:8443/global/auth`、`chatApiBaseUrl=https://127.0.0.1:8443`、`native-endpoint-profile.mode=selfhost`；Caddyfile 含 `/global/auth/api/auth/*`、`/global/auth/api/me`、`/v1/*`、`/api/auth/*`；历史 `edge-receipt` 记录 Caddy v2.11.9 的真实边缘验证 | 通过（生成器级 + 历史回执） |
| 不同账号凭据边界 | `test_d06_03_p0`：两账号独立群、跨账号 `store.role` 返回 `403 NOT_MEMBER`；refresh 轮换后旧 access/refresh 失效；logout 只撤销当前会话；适配器 harness 复验两个 access token 的身份与注销隔离；历史回执覆盖原版 SDK 的群列表/历史/快照/成员/发言跨账号 403 | 通过（审计级） |
| 端点 | `prepare-edge` 生成清单与路由检查通过；历史 `edge-receipt` 记录 `/cn/endpoint.json` 404、未启用路径拒绝、未认证 chat 401、原版 SDK auth 请求落 `/global/auth/...` | 通过（生成器级 + 历史回执） |
| 必要低阶段回归 | D06-02 协议回归 `test_desktop_qr_login` 6/6、`test_qr_login` 3/3、`device_sign_in_core` 6/6 通过；`test_auth.ExpiryAndTransport` 3/3、`test_signup.PersonalSignup` 4/4 通过 | 协议级通过；但集成候选含未验收 D06-02 P0 代码，见 4.3/5 |
| 正式合入 | 未合入；远端 `selfhost` 仍为目标基础 | **未完成** |

### 4.2 实际命令与可复核输出

1. D06-03 P0 当前代码状态级回归：

   ```sh
   cd selfhost/chat
   PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest test_d06_03_p0 -v
   ```

   结果：`Ran 1 test ... OK`。覆盖两个账号真实邮箱验证码状态机登录、身份不同、各自群隔离、跨账号 `403 NOT_MEMBER`、refresh 轮换后旧 access/refresh 失效且第二账号不受影响、logout 后第一账号 access/refresh 失效且第二账号仍可认证。

2. 当前 `auth_http.py` 正常入口适配器检查（临时脚本，直接调用真实 `install_auth` 注册的 handler）：

   ```sh
   python3 -B /tmp/d06_03_http_adapter.py
   ```

   结果：`ALL NORMAL-ENTRY ADAPTER CHECKS PASSED`。11 项断言：

   - `GET /api/auth/providers` 返回 `region=global`、`email=true`；
   - `POST /api/auth/discovery` 返回 `email_code`；
   - 两个账号经 `request-code` → `verify-code` 正常入口登录成功，`/api/me` 返回各自 membership；
   - 两账号 membership id 不同；
   - 第一账号 refresh 轮换成功，旧 access 401、旧 refresh 401；
   - 第二账号在第一次 refresh 后仍可访问 `/api/me`；
   - 第一账号 logout 后 access/refresh 均 401；
   - 第二账号在第一次 logout 后仍可访问 `/api/me`；
   - 缺 bearer 的 `/api/me` 401。

   该脚本使用最小 `aiohttp` import 桩，不是真实 HTTP/TLS 服务器；用于补足当前代码正常入口 handler 的请求/响应与状态码。

3. 端点生成器：

   ```sh
   node selfhost/deploy/prepare-edge.mjs --origin https://127.0.0.1:8443 \
     --out /tmp/edge-gen-d0603 --chat-port 3018 --region global
   ```

   结果：`Prepared global ...`；`public/endpoint.json` 的 `authApiBaseUrl` 为 `https://127.0.0.1:8443/global/auth`，`chatApiBaseUrl` 为 `https://127.0.0.1:8443`；`native-endpoint-profile.json` 的 `mode` 为 `selfhost`；Caddyfile 含 `/global/auth/api/auth/*`、`/global/auth/api/me`、`/v1/*`、`/api/auth/*`。未执行 `caddy validate`/`caddy run`（无 Caddy）。

4. **干净候选**验证（排除 D06-02 代码，验证 D06-03 自身可独立成立）：

   从 `6db73e9c`（V2.8 任务文档准备提交，不含 D06-02 代码）提取 `selfhost/chat`、`selfhost/deploy`、`packages/maker-shared`，放入临时目录，再只加入 `ee7187d4` 的 `selfhost/chat/test_d06_03_p0.py`：

   ```sh
   cd /tmp/d06-03-clean/selfhost/chat
   PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest test_d06_03_p0 -v
   ```

   结果：`Ran 1 test ... OK`。同一干净树运行 `prepare-edge.mjs`，清单与 profile 断言、Caddy 路由断言均 PASS。这说明 D06-03 P0 不依赖 D06-02 代码，干净候选可行。

5. 回归与辅助检查：

   ```sh
   cd selfhost/chat
   PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest test_d06_03_p0 test_desktop_qr_login -v
   ```

   结果：7/7 PASS（D06-03 1 项 + D06-02 二维码协议 6 项）。

   ```sh
   node --test selfhost/tests/device_sign_in_core.test.mjs
   ```

   结果：6/6 PASS。

   `test_qr_login` 3/3 PASS、`test_auth.ExpiryAndTransport` 3/3 PASS、`test_signup.PersonalSignup` 4/4 PASS（均使用最小 aiohttp import 桩运行真实状态/存储逻辑；不是完整 HTTP 套件）。

   静态检查：D06-03 提交 `test_d06_03_p0.py` 语法检查通过；候选相对目标基础 `git diff --check` 通过；新增测试/文档无凭据或私钥特征。

6. 历史已验收回执核对：

   - `selfhost/tests/auth-isolation-20261201.json`：`dualClient.result=PASS`，2 账号、2 客户端、2 SMTP 投递、52 次 HTTP（26×200、9×401、17×403）；检查包含 distinct identities、room/history isolation before/after refresh、cross-account reads/writes rejected、refresh rotation invalidates old credentials、logout revokes access and refresh、other account unaffected by logout。边界：base `84ee8c08...` 不在当前仓库；scope 明确不含图形客户端/真实账号。
   - `selfhost/tests/edge-receipt.json`：Caddy v2.11.9；端点/原生发现 PASS；原版 SDK auth 请求、chat bearer、refresh、logout 后 401、未启用路径 404、未认证 chat 401；QR 项 `physicalScan=false`（历史边界）。该回执与 `edge.py`、`edge_manifest.mjs` 一起作为端点/边缘证据。
   - `selfhost/tests/UPSTREAM-AUTH.zh-CN.md` 的 2026-12-07 D06-03 P0 审计节记录上述复用边界。

### 4.3 未执行项（不得视为本轮通过）

- `selfhost/tests/upstream_auth_isolation.py`、`selfhost/tests/edge.py` 在当前候选上的真实 HTTPS/SMTP/Caddy 重跑；
- 原版 `CindyAuthClient` 在当前候选上的真实双账号请求；
- Electron/真实图形客户端；
- P1 的两套真实 issuer、组织发现、区域/版本切换、企业 SSO。

## 5. 缺陷、风险与整改要求

### S1（集成阻断，必须整改）

- **固定集成候选包含未验收的 D06-02 P0 代码**：`ee7187d4` 的祖先包含 `13d0dd74`（D06-02 P0 业务/测试代码）和 `94e91128`（D06-02 验收报告）。`94e91128` 的 D06-02 结论是“P0-01 未通过；`clarification_candidate`”，真实桌面/手机和 HTTPS 端到端证据缺失。
- 若按提示直接执行 `git push origin ee7187d4:refs/heads/selfhost`，会把未验收的 D06-02 代码一并合入 `selfhost`，违反“按授权仅合入已验成果”。因此本轮**不执行合入**。
- 整改要求：准备一个只含 D06-03 已验证差异的候选。可由开发/集成方把 `ee7187d4` 的 3 个文件变更（`test_d06_03_p0.py`、`UPSTREAM-AUTH` D06-03 节、D06-03 `PROGRESS.md` 节）应用到 `bcf3f8d3`（含必要的 V2.8 任务文档准备提交 `6db73e9c`）之上，不携带 `13d0dd74`/`94e91128`。本轮已在 `6db73e9c` + `ee7187d4` 测试文件的干净树上验证 `test_d06_03_p0` 与端点生成均 PASS，证明该整改可行。
- D06-02 的 P0 真实设备/HTTPS 证据仍是 D06-02 自身的待澄清事项；不能作为 D06-03 的已验低阶段回归，也不能随 D06-03 合入。

### S2（非阻塞）

- **文档表述不准确**：D06-03 `PROGRESS.md` 称 `selfhost/deploy/prepare-edge.mjs` 与 `config/native-endpoint-profile.json` 的 `selfhost` profile 一致；当前仓库 `config/native-endpoint-profile.json` 实际为 `{"mode":"upstream"}`，`prepare-edge.mjs` 生成的是 `{"mode":"selfhost"}` 的独立 profile。生成器输出本身正确；建议把文档改为“生成的自建 `native-endpoint-profile.json`”，避免误读。

### 证据边界（需在最终验收中说明）

- 历史 `auth-isolation-20261201.json` 的 base `84ee8c08...` 不在当前仓库对象库中，无法从当前 Git 历史逐行复核；本轮核对的是回执内容、复跑脚本、当前未改动路径，以及当前代码的独立状态/适配器检查。若阶段要求“当前候选上的全新真实 HTTPS 正常入口回执”，需在获准环境重跑 `upstream_auth_isolation.py` 或等价双账号 HTTPS 流程；这属于环境/证据补充，不改变本轮 P0 功能审计的结论。

## 6. 合入情况

- 本轮**未执行** `git push origin ee7187d44e2ddc93314ee239bc4a07332f7e503a:refs/heads/selfhost`。
- 远端 `selfhost` 实际为 `bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5`，与目标基础一致。
- 未生成合入提交；无合入后回归。

## 7. 结论与结果

- D06-03 P0-01 的统一账号、正常入口登录/退出、版本/端点配置、不同账号凭据边界，在当前代码的状态/适配器检查、端点生成检查及既有已验收机器回执的范围内通过；未发现 D06-03 自身的 S0/S1 代码缺陷。
- 但固定集成候选 `ee7187d4` 包含未验收的 D06-02 P0 代码，不能合入；这是可整改的 S1 集成阻断。需要干净候选（仅含 D06-03 已验证差异）后重新验收合入；也可先在获准环境补齐 D06-02 的真实设备/HTTPS 验收，再评估是否允许其随分支合入。
- 本轮结果：`development_candidate`（退回开发/集成准备干净候选；不是 `review`，因为当前集成候选不是“待合入”的可信成果；也不是 `clarification_candidate`，因为 D06-03 功能判据可在当前审计范围通过，阻断是可通过重新准备候选整改的集成问题）。
- P1/P2 不因本轮 P0 审计晋升；A04 整体仍未完成。

## 8. 证据索引

- 开发候选：`ee7187d44e2ddc93314ee239bc4a07332f7e503a`（D06-03 提交相对父提交仅 3 个文件、+140）。
- 集成候选：`ee7187d44e2ddc93314ee239bc4a07332f7e503a`（相对目标基础含 D06-02 `13d0dd74` 与 D06-02 报告 `94e91128`）。
- 目标基础/远端主干：`bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5`。
- D06-02 验收报告：`docs/tasks/D06/D06-02/ACCEPTANCE.md`（提交 `94e91128...`），结论为 P0-01 未通过、clarification_candidate。
- 本轮机器可复核命令与输出见第 4 节；临时适配器脚本为 `/tmp/d06_03_http_adapter.py`，干净候选验证目录为 `/tmp/d06-03-clean`（容器临时文件，不随仓库提交）。

## 9. 第 2 轮独立验收（干净候选 `d2a79edf`）

### 9.1 复审对象

| 项目 | 值 |
| --- | --- |
| 阶段/轮次 | P0 / 第 2 轮（复审，追加） |
| 开发候选 | `d2a79edf466fc6c2b30caa199dff116729962825` |
| 集成候选 | `d2a79edf466fc6c2b30caa199dff116729962825`（控制器固定） |
| 目标基础 | `bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5` |
| 目标主干 | `selfhost` |
| 工作分支 | `sop/aindy-v28-d06-20261206` |
| 复审日期 | 2026-12-07 |

候选核验：

- `git rev-parse HEAD` = `d2a79edf466fc6c2b30caa199dff116729962825`；工作树干净。
- `git ls-remote origin refs/heads/sop/aindy-v28-d06-20261206` = `d2a79edf466fc6c2b30caa199dff116729962825`。
- `git ls-remote origin refs/heads/selfhost` = `bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5`（本轮复审开始时未推进）。
- `git diff --stat bcf3f8d3 d2a79edf`：14 个文件、`+1134`；相对目标基础只包含任务文档、`selfhost/chat/test_d06_03_p0.py`、`selfhost/tests/UPSTREAM-AUTH.zh-CN.md` 的 D06-03 审计节。
- **最终树不含 D06-02 产品代码**：`selfhost/chat/desktop_qr_login.py`、`selfhost/chat/test_desktop_qr_login.py`、`packages/auth-client/src/desktopQrLogin.ts`、`packages/auth-client/src/desktopQrLoginPayload.ts`、`apps/desktop/src/renderer/components/login/DesktopQrLoginPanel.tsx`、`selfhost/deploy/device-sign-in*` 在 `d2a79edf` 中均不存在。
- `selfhost/chat/auth.py`、`selfhost/chat/store.py`、`selfhost/chat/server.py`、`selfhost/chat/auth_http.py`、`selfhost/deploy/prepare-edge.mjs` 相对目标基础无改动。
- 候选历史包含 D06-02 提交 `13d0dd74` 及其显式回退 `d2a79edf`；最终树已复核为干净，回退是控制器固定候选的一部分，未改写历史。

### 9.2 S1/S2 整改复核

- **S1（集成阻断）已整改**：`d2a79edf` 的最终树不再包含未验收的 D06-02 P0 产品代码；D06-02 的原始提交仅作为历史保留，D06-02 任务文档/验收报告仍作为历史证据。按候选最终树合入不会把 D06-02 产品代码带入主干。
- **S2（文档表述）已整改**：D06-03 `PROGRESS.md` 新增“干净集成候选准备（响应 S1/S2）”节，已把 `config/native-endpoint-profile.json`（仓库值 `{"mode":"upstream"}`）与 `prepare-edge.mjs` 生成的自建 `{"mode":"selfhost"}` profile 区分开。该表述与当前仓库实际一致。

### 9.3 复审实测

1. D06-03 P0 状态级回归：

   ```sh
   cd selfhost/chat
   PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest test_d06_03_p0 -v
   ```

   结果：`Ran 1 test ... OK`。覆盖两个账号真实邮箱验证码状态机登录、身份不同、各自群隔离、跨账号 `403 NOT_MEMBER`、refresh 轮换后旧 access/refresh 失效且第二账号不受影响、logout 后第一账号 access/refresh 失效且第二账号仍可认证。

2. 当前最终树（干净候选）正常入口适配器检查：

   ```sh
   python3 -B /tmp/d06_03_http_adapter.py
   ```

   结果：`ALL NORMAL-ENTRY ADAPTER CHECKS PASSED`。11 项断言覆盖 providers/discovery、两账号 request-code → verify-code 登录、`/api/me` 各自身份、refresh 轮换、旧 access/refresh 401、第一账号 refresh/logout 不影响第二账号、缺 bearer 401。该检查直接调用最终树的真实 `auth_http.py` `install_auth` handler；使用最小 `aiohttp` import 桩，不是真实 HTTP/TLS。

3. 端点/版本配置：

   ```sh
   node selfhost/deploy/prepare-edge.mjs --origin https://127.0.0.1:8443 \
     --out /tmp/edge-gen-d0603-r2 --chat-port 3018 --region global
   ```

   结果：`authApiBaseUrl=https://127.0.0.1:8443/global/auth`、`chatApiBaseUrl=https://127.0.0.1:8443`、`native-endpoint-profile.mode=selfhost`；Caddyfile 含 `/global/auth/api/auth/*`、`/global/auth/api/me`、`/v1/*`、`/api/auth/*`。未执行 `caddy validate`/`caddy run`（无 Caddy）。

4. 低阶段回归：

   - `test_qr_login` 3/3 PASS（原“已登录电脑出码、手机 App 领取”方向的状态机）；
   - `test_auth.ExpiryAndTransport` 3/3 PASS；
   - `test_signup.PersonalSignup` 4/4 PASS；
   - D06-02 的 `test_desktop_qr_login`/`device_sign_in_core` 在本干净候选最终树中已不存在（D06-02 代码被移除），本轮不以它们作为 D06-03 的回归。

   上述测试均用最小 aiohttp import 桩运行真实状态/存储逻辑；不是完整 HTTP 套件。

5. 静态与差异检查：

   - `git diff --check bcf3f8d3 d2a79edf` 通过；
   - `selfhost/chat/test_d06_03_p0.py` 语法检查通过；
   - 新增文件无凭据/私钥特征；
   - 最终树相对目标基础只新增测试/文档，未改业务代码。

6. 历史已验收回执：与第 1 轮相同，`auth-isolation-20261201.json`（2 账号、2 SMTP、52 HTTP：26×200/9×401/17×403）与 `edge-receipt.json`（Caddy v2.11.9、端点/原版 SDK/未认证 chat 401）作为既有已验收机器回执引用；`auth-isolation` 的 base `84ee8c08...` 不在当前仓库对象库，真实 HTTPS 未在当前候选重跑，边界与第 1 轮相同。

### 9.4 逐项结论（第 2 轮）

| 判据 | 结果 |
| --- | --- |
| 统一自有账号 | 通过（当前状态/适配器 + 历史回执） |
| 正常入口登录、退出 | 通过（当前适配器级 + 历史已验收回执；真实 HTTPS 未在当前候选重跑） |
| 版本配置 | 通过（生成器级 + 历史回执；S2 文档已修正） |
| 不同账号凭据边界 | 通过（当前状态/适配器 + 历史回执） |
| 端点 | 通过（生成器级 + 历史回执） |
| 必要低阶段回归 | 通过（`test_qr_login` 3/3、`test_auth.ExpiryAndTransport` 3/3、`test_signup.PersonalSignup` 4/4；干净候选无 D06-02 代码） |
| 集成差异 | 通过：最终树相对 `bcf3f8d3` 仅 14 个测试/文档文件，+1134；无业务代码改动 |
| 正式合入 | 待本轮执行（见第 10 节） |

### 9.5 第 2 轮结论

- S1/S2 已整改；干净候选 `d2a79edf` 的最终树不含未验收的 D06-02 产品代码，P0-01 的审计/适配器判据与端点/回归检查通过；未发现 D06-03 自身的 S0/S1 代码缺陷。
- 按控制器授权，准备将 `d2a79edf466fc6c2b30caa199dff116729962825` 合入 `selfhost`；实际合入与远端核实结果见第 10 节。

## 10. 合入尝试与保护检查（第 2 轮复审后）

- 2026-12-07 按控制器授权尝试：

  ```sh
  git push origin d2a79edf466fc6c2b30caa199dff116729962825:refs/heads/selfhost
  ```

- 结果：受保护 git 拒绝，输出 `protected git: integration approval not recorded; keep review pending`，`PUSH_EXIT=1`。
- 远端核实：`git ls-remote origin refs/heads/selfhost` 仍为 `bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5`；没有发生合入，也没有合入提交 SHA。
- 结论：D06-03 P0-01 的审计/适配器判据与干净候选检查通过；正式合入等待集成审批记录，按保护检查保持待验收（`review`），不绕过审批、不重复推送。合入后如需回归，将在审批和合入实际发生后按本轮同一测试集复核。
