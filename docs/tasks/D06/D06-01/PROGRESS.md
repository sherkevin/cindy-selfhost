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
