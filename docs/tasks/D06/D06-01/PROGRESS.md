# D06-01 · 凭据保存与账号恢复 · 完成情况

## 2026-12-04 · 迁移摘要

- 历史状态为待开发。已有服务端凭据恢复证据。
- 验证隔离系统凭据存储和原版账号恢复。
- 没有未完成的直接前置任务。
- 沿用[原始需求与验收标准](PRD.md)，局部验证不改变完整验收条件。

## 2026-12-04 22:25 · 客户端凭据重启恢复完成

- 实际成果：新增客户端凭据专项 `selfhost/tests/client_credential_restart.py` 与 `.mjs`。在私有 D-Bus 会话的全新 GNOME Keyring 中，用 Host 真实 safeStorage 凭据库与固定 v0.1.150 认证客户端完成：登录写入桌面 `v11`、0600 密文；重启客户端与服务后重新装载并轮换；服务撤销后刷新得到确定性 401；等待真实一分钟限制后重新验证同一邮箱，成员与群聊 actor 不变；再次重启仍可装载；移除钥匙串条目后以 `CREDENTIAL_STORE_UNAVAILABLE` 拒绝明文回退。
- 测试证据：新专项 PASS（5 个客户端阶段、14 次认证与群聊请求，[机器可读证据](../../../../selfhost/tests/client-credential-restart-20261204.json)）；认证相关模块 `test_auth`、`test_signup`、`test_qr_login` 共 15/15 通过（378.158 秒），其中包含控制器指定的 `test_auth.PersonalLogin.test_refresh_survives_service_restart`。完整后端套件在共享高负载主机上启动后未在本次窗口内跑完，已停止，不声明全量通过。
- 关键决策：采用 Host 的桌面 safeStorage 兼容边界作为客户端凭据库（该模块读写 Desktop 既有记录），系统钥匙串真实且隔离；未启动 Electron 图形界面，未改产品代码或技术路线。A05 升至「已验」，未验边界在验证记录中列明。
- 剩余工作：本行判据内无剩余项；Electron 图形界面、macOS Keychain、Windows DPAPI、丢失邮箱后的账号恢复、组织 SSO 与账号切换不在本行自托管范围。
- 阻塞：无。
- 候选完整 SHA：`e9be2776b0a762c16e2a232dff5a55be246e9877`
- 可复核证据：`selfhost/chat/AUTH.md` 新增「Client credential store across a client restart」、`selfhost/docs/VERIFICATION.zh-CN.md` 同日条目、`selfhost/tests/client-credential-restart-20261204.json`。

## 2026-12-04 · 交件候选说明

- 被验代码提交：`e9be2776b0a762c16e2a232dff5a55be246e9877`。修改后专项再次 PASS（5 个客户端阶段、14 次认证与群聊请求）；该提交包含客户端凭据专项、机器可读证据和产品代码。
- 交件候选：`09db3f3790ed888d6635913c531905c520594b34`。两提交的 `selfhost/tests` 无差异；后者仅在其上追加可公开证据文档和 parity 状态。
- 采用该候选的原因：交件规则要求候选之后的提交只能改动本任务文档目录；已推送的证据文档提交同时包含 `selfhost/` 文档，若直接以被验代码提交交件会被判为后续改动越界。为避免改写已推送历史，以包含同一被验代码树的顶端提交交件。

## 2026-12-04 23:17 · 独立验收通过（待合入）

- 验收对象：固定候选 `09db3f3790ed888d6635913c531905c520594b34`；源分支 `codex/aindy-d06-goal-20261204`；目标主干 `selfhost`。候选之后的提交只改本文件，`selfhost/`、`apps/`、`packages/` 与候选无差异。
- 专项结果：在私有 D-Bus 会话的全新 GNOME Keyring 中独立复跑候选专项，PASS（5 个客户端阶段、14 次认证与群聊请求）。覆盖 `v11` 密文与 `0600`、客户端与服务重启后重新装载并轮换、撤销后确定性 `401`、等待真实一分钟限制后同账号重新验证、再次重启、钥匙串不可用时 `CREDENTIAL_STORE_UNAVAILABLE` 失败关闭。
- 补充对照：以桌面实际记录形态 `{version:1, realm, refreshToken}`（不带 Host 设备字段）复跑同一流程，仍 PASS；确认 Host 记录扩展没有掩盖桌面记录路径。
- 回归：`test_auth`、`test_signup`、`test_qr_login` 共 15/15 通过（330.7 秒），含 `test_auth.PersonalLogin.test_refresh_survives_service_restart`；parity 核对为 18 已验 / 24 局部 / 38 未验。
- 差异与合规：候选相对主干只新增测试、机器可读证据与文档，未改业务代码；未发现绝对路径、凭证、令牌或内部日志。完整后端套件未在本轮窗口跑完，不声明全量通过。
- P2（不阻塞）：本文件此前称被测代码提交包含产品代码，实际只含测试与证据；`AUTH.md` 的「移除钥匙串条目」实际以不存在的 application 查询触发，建议改为「不可读」；Electron GUI、macOS Keychain、Windows DPAPI 等仍为已列明的范围边界。
- 结论：必需验收项全部通过，无 P0/P1，准备合入 `selfhost`。
- 剩余工作：执行合入，回填实际合入 SHA 与合入后回归证据，再次发布并提交 `accepted`。
- 阻塞：无。
- 验收报告：`docs/tasks/D06/D06-01/ACCEPTANCE.md`。

## 2026-12-04 23:20 · 合入完成（accepted）

- 合入目标：`selfhost`；合入提交 `afab3e2711f2c06462068f23535c6563703bb988`；被验候选 `09db3f3790ed888d6635913c531905c520594b34`。
- 远端核实：`git ls-remote origin refs/heads/selfhost` 返回上述合入 SHA；合入补丁仅含候选的三个提交（`3880909f`、`e9be2776`、`09db3f37`），未包含验收文档提交。
- 内容核实：合入提交中的专项测试、机器可读证据与 `selfhost/chat/AUTH.md` 的 Git blob 哈希与候选完全一致。
- 回归证据：控制器合入返回 `regression: passed`、`checks: 1`；合入前独立专项 PASS（5 阶段、14 次请求）与认证模块 15/15 通过。
- 结论：必需验收项与合入均完成，结果 `accepted`；无剩余工作，无阻塞。


## 2026-12-06 · V2.8 迁移检查点（非生产）

- 原状态：已完成；迁移候选状态：P0 已完成。
- 原 PRD/进展/验收固定来源均保留。
- 当前前置：无。
- P0 证据：原完整验收记录与正式主干证据已核对；正式主干 bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5。仅迁移有效历史证据，不宣称本次执行新产品测试，未获得 P1/P2 验收。
- https://github.com/sherkevin/cindy-selfhost/blob/fccdc801345faee1a529d473d6308c868351ee7e/docs/tasks/D06/D06-01/ACCEPTANCE.md
- 旧 Git 进展保留为证据检查点；新版完成情况迁移为唯一在线文档，生产启用前由控制器完成同步验收。
