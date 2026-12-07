# D06-02 · 桌面回调与手机扫码 · 独立验收报告

## 1. 本轮信息

| 项目 | 值 |
| --- | --- |
| 验收阶段 | P0（P0/P1/P2 中的 P0） |
| 验收轮次 | 第 1 轮（首次验收） |
| 验收日期 | 2026-12-07 |
| 开发候选 | `13d0dd7432d12bc2bdf79833e9483ea5a8306d71` |
| 集成候选 | `13d0dd7432d12bc2bdf79833e9483ea5a8306d71`（控制器固定；其父提交 `6db73e9c` 为 V2.8 任务文档准备提交） |
| 目标基础提交 | `bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5` |
| 目标主干 | `selfhost` |
| 工作分支 | `sop/aindy-v28-d06-20261206` |
| 本轮结论 | **P0-01 未通过；申请外部协助（待澄清）** |
| 合入情况 | **未合入**；远端 `selfhost` 仍为 `bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5` |

固定对象核验：

- `git rev-parse HEAD` = `13d0dd7432d12bc2bdf79833e9483ea5a8306d71`；工作树干净。
- `git ls-remote origin refs/heads/sop/aindy-v28-d06-20261206` = `13d0dd7432d12bc2bdf79833e9483ea5a8306d71`。
- `git ls-remote origin refs/heads/selfhost` = `bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5`（目标基础，未推进）。
- 相对目标基础的差异共 50 个文件、`+3637/-57`；其中 `packages/auth-client/src/client.ts`、`packages/auth-client/src/types.ts`、`selfhost/chat/qr_login.py`、`selfhost/chat/server.py` 均无改动；`git diff --check` 无空白错误。

## 2. 验收依据

- PRD P0-01：`真实桌面/手机成功领取，超时、取消、重复领取及未授权请求均被拒。使用原规定获准测试环境，留存实际证据及必要的低阶段回归；核实正式合入后才计本级完成。`
- 原矩阵 A03 完整判据：`验证授权、手机领取、超时和取消，以及重复领取被拒`。
- 2026-12-04 用户确认：P0 使用手机网页确认和授权，不强制安装 APP；二维码只关联短期、一次性的登录请求；通过官方产品入口完成桌面回调；手机明确确认；验证成功领取、超时、取消、重复领取拒绝以及未授权请求拒绝。
- PRD P0 待澄清事项：`必要时外部条件失效则按 SOP 退回澄清`。
- 目标候选自述（`PROGRESS.md` 2026-12-07 节）：`未在本轮声称真实桌面/手机浏览器或 HTTPS 端到端通过`，并明确把真实 HTTPS/设备证据留待`具备原规定获准环境的下一轮`。

## 3. 验收环境与限制

本轮实际工作区为 `/media/data3/dengkw/projects/cindy-selfhost-work/pi-v28/D06/qa`。代码树除 `.git` 和本任务文档目录外为只读；本报告只修改本任务文档目录。

实测环境（可复核）：

- Python `3.10.12`；无 `aiohttp`、无 `aiosmtpd`、无 `pip`。
- Node `v24.22.1`；无 `zod`、无 `esbuild`、无 `node_modules`、无 `playwright`。
- 无 `caddy`；`openssl 3.0.2` 可用。
- 无 Electron；`chromium-browser` 只是 snap 启动脚本，容器内没有 snapd/Chromium 可执行文件；无 Firefox。
- 无外网（`getent hosts pypi.org` 无结果；`npm` 报 `EAI_AGAIN`）。

因此本轮**不能**执行：

- `selfhost/tests/edge.py`（需要 aiohttp、aiosmtpd、Caddy、esbuild、zod、真实回环 HTTPS）；
- `selfhost/tests/upstream_auth.mjs` / `upstream_qr.mjs` 的原版 SDK 打包运行（需要 esbuild + zod@4.3.6）；
- `apps/desktop` 的 Electron 登录界面或 vitest 套件（无 node_modules/Electron）；
- 真实桌面/手机浏览器、真实摄像头扫码或移动端浏览器渲染；
- `selfhost/chat` 的完整 `unittest` 套件中依赖真实 aiohttp 的 HTTP/WS 测试。

这不是用模拟结果替代规定验证：上述项目在本报告中均明确标记为“未执行/未验证”，没有写成通过。

## 4. 实际执行与逐项结果

### 4.1 P0-01 逐项判据

| 判据 | 实际执行 | 结果 |
| --- | --- | --- |
| 真实桌面/手机成功领取 | 未能启动真实桌面 Electron、真实手机浏览器或等价的获准真机环境；原版 SDK over HTTPS 的 `edge.py` 也因依赖缺失未执行 | **未验证（阻塞）** |
| 官方手机网页入口 | `node --test selfhost/tests/device_sign_in_core.test.mjs` 6/6 通过；`test_desktop_qr_login` 验证页面资产存在、无凭据、同源脚本；`prepare-edge.mjs` 实际生成 Caddy 目录与四个静态文件 | 静态/核心逻辑通过；**真实浏览器未验证** |
| 超时拒绝 | 状态机测试：`test_timeout_cancel_and_wrong_proofs_are_rejected`；适配器检查：到期 `inspect` 返回 `expired`、`claim` 返回 `410 QR_LOGIN_EXPIRED`、`poll` 返回 `expired` | 通过（协议/适配器级） |
| 取消 | 状态机测试：取消后 `poll` 返回 `cancelled`、`claim` 返回 `409`；适配器检查同结论 | 通过（协议/适配器级） |
| 重复领取被拒 | 状态机测试：第二次 `claim` 返回 `409 QR_LOGIN_STATE_CONFLICT`；适配器检查同结论；已领取后重复 `poll` 返回 `expired` | 通过（协议/适配器级） |
| 未授权请求拒绝 | 覆盖未登录/空 token、非 Web 会话（桌面桌面令牌）、错误扫码凭据、错误轮询凭据、跨账号确认、领取后无权再决策；状态机与适配器检查均返回预期 401/403/409 | 通过（协议/适配器级） |
| 低阶段必要回归 | `test_qr_login` 3/3 通过（原“已登录电脑出码、手机 App 领取”方向的状态机）；`test_auth.ExpiryAndTransport` 3/3 通过；`test_signup.PersonalSignup` 4/4 通过；`test_desktop_qr_login` 6/6 通过 | 部分通过；完整 `test_auth`/`test_signup` HTTP 与完整后端套件未执行（缺 aiohttp） |
| 正式合入 | 未合入；远端 `selfhost` 仍为目标基础 | **未完成** |

结论：`真实桌面/手机成功领取` 是 P0-01 的必需判据，本轮没有取得该证据；因此 P0-01 不能判定通过，不能进入合入。

### 4.2 实际命令与可复核输出

1. 桌面二维码协议状态机：

   ```sh
   cd selfhost/chat
   PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest test_desktop_qr_login -v
   ```

   结果：`Ran 6 tests ... OK`。覆盖真实邮箱验证码领取/校验后的 Web 会话、成功换取桌面会话且可刷新、重复领取、超时、取消、错误扫码/轮询凭据、未登录、非 Web 会话、跨账号确认、批准后撤销原 Web 会话、页面资产不含凭据。

2. 官方手机网页核心逻辑：

   ```sh
   node --test selfhost/tests/device_sign_in_core.test.mjs
   ```

   结果：6/6 PASS。覆盖 fragment 编解码、非 Cindy/旧二维码区分、双语状态/错误文案、API 只把 token 放在 Authorization 头、页面静态资源无凭据。

3. 原 QR 方向回归（环境无 aiohttp，使用最小 import 桩运行真实状态机）：

   ```sh
   cd selfhost/chat
   python3 -B - <<'PY'
   import sys, types, unittest
   aiohttp = types.ModuleType("aiohttp"); aiohttp.web = types.SimpleNamespace()
   sys.modules["aiohttp"] = aiohttp
   import test_qr_login
   unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromModule(test_qr_login))
   PY
   ```

   结果：`Ran 3 tests ... OK`。覆盖到期、跨重启、同账号另一台电脑无权批准、批准后撤销原桌面会话；本轮未改 `qr_login.py`。

4. 认证低阶段纯逻辑回归（同样使用 import 桩；真实 `EmailAuth`/`Store`/SQLite）：

   ```sh
   cd selfhost/chat
   python3 -B - <<'PY'
   import sys, types, unittest
   # 注入最小 aiohttp 占位后加载 test_auth / test_signup 的纯单元测试
   PY
   ```

   结果：`test_auth.ExpiryAndTransport` 3/3 PASS（OTP/access 到期、撤销每条凭据、明文 SMTP 只允许回环且无凭据）；`test_signup.PersonalSignup` 4/4 PASS（注册确认、并发登记复用、旧客户端成功形状、旧库打开后既有会话仍有效）。这两组只验证状态/存储逻辑，不验证 HTTP 适配器。

5. 新桌面二维码 HTTP 适配器（真实 `install_desktop_qr_login` 注册的路由 handler，临时验收脚本）：

   ```sh
   python3 -B /tmp/d06_adapter_check.py
   ```

   结果：`ALL ADAPTER CHECKS PASSED`。18 项断言包括：

   - 建码成功，响应不包含轮询 secret；
   - `inspect` 返回 `pending` 及设备名/平台；
   - 非 `desktop` clientType 建码 `403 QR_LOGIN_DESKTOP_REQUIRED`；
   - 未登录 `claim` `401 INVALID_TOKEN`；桌面令牌 `claim` `403 QR_LOGIN_WEB_REQUIRED`；
   - Web 会话成功领取；重复领取 `409 QR_LOGIN_STATE_CONFLICT`；
   - 跨账号 `decision` `409`；同一 Web 会话允许 `approved`；
   - 错误轮询 secret `401 INVALID_QR_LOGIN`；正确 secret 只领取一次，第二次 `expired`；
   - 取消后 `poll` 为 `cancelled`、`claim` 为 `409`；
   - 到期后 `inspect` 为 `expired`、`claim` 为 `410 QR_LOGIN_EXPIRED`、`poll` 为 `expired`；
   - 错误扫码凭据 `401 INVALID_QR_LOGIN`；
   - 建码限流在 30 次后触发 `429 RATE_LIMITED`。

   该脚本直接调用真实 handler，不是真实 HTTP/TLS；用于补足 `test_desktop_qr_login.py` 未覆盖的路由/状态码映射。

6. 边缘生成器：

   ```sh
   node selfhost/deploy/prepare-edge.mjs --origin https://127.0.0.1:8443 \
     --out /tmp/edge-gen-check --chat-port 3180
   ```

   结果：生成 `Caddyfile`、`native-endpoint-profile.json`、`endpoint.json` 及四个 `device-sign-in` 静态文件；Caddyfile 含 `/device-sign-in/` 的静态路由、无凭据查询参数、CSP/Referrer-Policy/Cache-Control，以及 `/api/auth/*` 到聊天服务的路由。**未执行 `caddy validate`/`caddy run`**（无 Caddy）。

7. 语法与静态检查：

   - `desktop_qr_login.py`、`auth_http.py`、`test_desktop_qr_login.py` 用 `compile()` 检查通过；
   - `device-sign-in-app.mjs`、`device-sign-in-core.mjs`、`prepare-edge.mjs` 的 `node --check` 通过；
   - 对候选新增文件做私钥/口令特征扫描，无结果；
   - 目标基础到候选的 `git diff --check` 通过。

### 4.3 未执行项（不得视为通过）

- `selfhost/tests/edge.py`（真实 HTTPS + 原版 SDK + Caddy + 真实邮件投递链路）。
- `selfhost/tests/upstream_auth.mjs` 的 `verifyDesktopQrFlow`（真实 SDK `DesktopQrLoginClient`、官方页面头、真实 HTTPS）。
- Electron 桌面登录页、`qrcode` 渲染、IPC 轮询/取消、`completeLogin` 持久化的实际运行。
- 真实手机浏览器打开 `/device-sign-in/`、邮箱验证码登录、明确允许/拒绝；真实设备扫码。
- 完整 `selfhost/chat` 后端回归（尤其依赖 aiohttp 的 `test_auth.PersonalLogin`、`test_signup.SignupHttpContract`、`test_contract` 等）。
- `apps/desktop` 的 vitest/TypeScript 构建（无 node_modules）。

## 5. 缺陷、风险与整改要求

### S2（非阻塞）

- **限流计数在失败请求上回滚**：`install_desktop_qr_login` 的 `route` 把 `auth.rate(...)` 与状态机调用放在同一个 `transaction(True)` 中；状态机抛出 `ApiError`（如错误扫码凭据）时整个事务回滚，限流桶不增加。代码注释称“每次尝试都计数，并在证明检查前提交桶”，与实际行为不符。
  - 可复核证据：`/tmp/d06_rate_probe.py` 连续 300 次错误 `inspect` 请求，全部得到 `401 INVALID_QR_LOGIN`，`RATE_LIMITED` 为 0；而建码成功 30 次后确实触发 `429`。
  - 影响评估：扫码/轮询凭据为 256-bit 随机值并使用常量时间摘要比较，实际暴力猜测不可行；因此不构成本轮 P0 的 S0/S1，但建议修正注释，或把限流计数放到独立事务/证明检查之前，使失败尝试也计入配额。

### 未决阻塞（非代码缺陷）

- **P0-01 的真实桌面/手机成功领取证据缺失**。开发候选自述也明确将真实 HTTPS/设备证据留到下一轮；本轮 QA 环境没有执行该验证所需的依赖和真实设备。根据 PRD P0“必要外部条件失效则按 SOP 退回澄清”，需要外部协助提供获准测试环境，或明确可接受的等价验证范围。不得以本报告中的协议/适配器测试替代该必需证据。

### 已检查但未发现的问题

- 未发现 P0 要求范围内的数据错误、越权领取、重复领取成功、取消/超时后仍签发会话等 S0/S1 代码缺陷。
- 未发现候选引入上游固定 `CindyAuthClient`/`types.ts` 改动；未发现候选包含凭据或私钥。

## 6. 合入情况

- 本轮**未执行** `git push origin 13d0dd7432d12bc2bdf79833e9483ea5a8306d71:refs/heads/selfhost`。
- 远端 `selfhost` 实际为 `bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5`，与目标基础一致。
- 未生成合入提交；无合入后回归。

## 7. 结论与申请

- P0-01 的协议/适配器级反例（超时、取消、重复领取、未授权）全部通过；但 P0-01 明确要求的**真实桌面/手机成功领取**没有取得可复核证据，因此 P0 不能判定通过，**不申请合入**。
- 未发现可整改的 S0/S1 代码缺陷；发现 1 项非阻塞 S2 限流计数问题。
- **申请外部协助**：提供原规定获准测试环境（aiohttp 3.14.5、aiosmtpd、Caddy、esbuild、zod@4.3.6、Electron/Playwright 或等价的真实浏览器，以及真实桌面/手机或明确批准的等价设备/浏览器环境），以便执行 `selfhost/tests/edge.py`、原版 SDK 的 `verifyDesktopQrFlow`、桌面登录页与手机页面真实流程；若物理设备不可用，请明确 P0 是否接受“原版 SDK over HTTPS + 真实浏览器/设备角色”作为等价证据。
- 本轮结果建议：`clarification_candidate`。未达到 `review`（必需项未通过）或 `done_candidate`（未合入且必需项未通过）。

## 8. 证据索引

- 候选提交：`13d0dd7432d12bc2bdf79833e9483ea5a8306d71`（开发候选/集成候选）。
- 目标基础/远端主干：`bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5`。
- 本报告及 `PROGRESS.md` 的本轮追加内容为 QA 文档提交；提交 SHA 见本轮 `task-result submit`。
- 机器可复核命令与输出见第 4 节；临时适配器/限流脚本路径为 `/tmp/d06_adapter_check.py`、`/tmp/d06_rate_probe.py`（本轮容器临时文件，不随仓库提交）。
