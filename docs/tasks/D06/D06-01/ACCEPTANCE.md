# D06-01 · 凭据保存与账号恢复 · 验收报告

## 2026-12-04 23:17 · 第 1 轮独立验收

### 验收对象

- 固定候选：`09db3f3790ed888d6635913c531905c520594b34`
- 被测代码提交：`e9be2776b0a762c16e2a232dff5a55be246e9877`（候选在其上仅追加证据文档与 parity 状态，`selfhost/tests` 无差异）
- 源分支：`codex/aindy-d06-goal-20261204`
- 目标主干：`selfhost`
- 验收树核对：`git diff --stat 09db3f3..HEAD -- selfhost apps packages` 为空；候选之后的提交只改 `docs/tasks/D06/D06-01/PROGRESS.md`，未越过本任务文档范围。
- 判定依据：PRD 的 A05 判据「凭据重新装载，失效时重新验证而不丢失账号归属」；入口「登录后重启客户端」；条件「隔离系统凭据存储」。

### 逐项结果

| 序号 | 验收项 | 实际方法 | 实际结果 | 结论 |
| --- | --- | --- | --- | --- |
| 1 | 凭据写入隔离系统凭据存储 | 私有 D-Bus 会话中新建 GNOME Keyring 登录集合，`XDG_DATA_HOME` 指向本轮临时目录；Host 真实 safeStorage 边界写入固定 v0.1.150 认证客户端的会话 | 生成桌面 `safeStorage` `v11` 密文，文件权限 `0600`；钥匙串往返正常 | 通过 |
| 2 | 客户端重启后重新装载 | 每个阶段为独立 Node 进程；服务进程在同一 SQLite 库上停止并重启 | 重新装载会话，`adopted=true`、`rotated=true`，`/api/me` 与群聊 `/v1/me` 仍为同一账号 | 通过 |
| 3 | 失效时重新验证且不丢账号归属 | 服务撤销该登录后刷新存储凭据；等待真实一分钟限制，再用同一邮箱验证 | 刷新得到确定性 `401`；重新验证后成员 ID 与群聊 actor 均不变，未新建账号 | 通过 |
| 4 | 再次重启仍可装载 | 重新验证后的凭据再起一个客户端进程刷新 | 再次装载并轮换，账号一致 | 通过 |
| 5 | 钥匙串不可用时不回退明文 | 以不存在的 application 查询钥匙串 | 返回 `CREDENTIAL_STORE_UNAVAILABLE`，无明文回退 | 通过 |
| 6 | 认证相关真实回归 | `test_auth`、`test_signup`、`test_qr_login` | 7 + 5 + 3 = **15/15 通过**，用时 330.7 秒；含 `test_auth.PersonalLogin.test_refresh_survives_service_restart` | 通过 |
| 7 | 差异范围与资料合规 | 逐项核对候选相对主干的完整差异 | 仅新增本任务专项测试、机器可读证据和文档；未改业务代码；未发现绝对路径、凭证、令牌或内部日志 | 通过 |

机器可读结果：`selfhost/tests/client-credential-restart-20261204.json`（5 个客户端阶段、14 次认证与群聊请求，`result=PASS`）。独立复跑生成同结构结果。

### 复跑记录

- 命令：`python selfhost/tests/client_credential_restart.py --upstream . --esbuild <esbuild> --zod <zod@4.3.6> --secret-tool <secret-tool>`
- 环境：Python 3.12.16、Node v20.20.2、GNOME Keyring 40.0、私有 D-Bus 会话、全新 `XDG_DATA_HOME`；账号与流量均为 `example.invalid` 合成数据。
- 环境适配：本机临时路径超过 Unix 套接字路径上限，故通过 PATH 包装器为 keyring daemon 指定短控制目录；候选测试的断言、产品代码路径和账号流程未改动。
- 独立结果：PASS，5 个阶段、14 次认证与群聊请求。
- 补充探索：把存储记录改为桌面实际写入的 `{version:1, realm, refreshToken}` 形态（不带 Host 设备字段）后，重新装载、刷新与失效再验证仍 PASS。该对照只改记录形态，不改断言，用于确认 Host 记录扩展没有掩盖桌面记录路径。

### 发现

- P0：无。
- P1：无。
- P2（不阻塞交付）：
  1. `PROGRESS.md` 称被测代码提交包含产品代码，但该提交实际只新增测试与证据；产品凭据代码为既有实现。建议修正措辞。
  2. `selfhost/chat/AUTH.md` 写「移除钥匙串条目」，实际阶段以不存在的 application 查询触发失败；行为等价，建议改为「钥匙串条目不可读」。
  3. 未覆盖 Electron GUI 的 `safeStorage` 调用、macOS Keychain、Windows DPAPI、丢失邮箱后的账号恢复、组织 SSO 与连续不可读升级状态机；证据文档已列明，属本行范围边界。
- 证据边界：本行判据在 Linux 隔离 GNOME Keyring 上真实验证；其他平台凭据库未验。

### 结论

必需验收项全部通过，无阻塞交付的缺陷，建议合入固定候选 `09db3f3790ed888d6635913c531905c520594b34`。合入提交与合入后回归见下方追加。

### 合入结果 · 2026-12-04 23:20

- 目标主干：`selfhost`
- 合入提交：`afab3e2711f2c06462068f23535c6563703bb988`
- 被验候选：`09db3f3790ed888d6635913c531905c520594b34`
- 源分支：`codex/aindy-d06-goal-20261204`
- 远端核实：`git ls-remote origin refs/heads/selfhost` 返回 `afab3e2711f2c06462068f23535c6563703bb988`；合入提交的补丁由候选的三个提交（`3880909f`、`e9be2776`、`09db3f37`）组成，未夹带验收文档提交。
- 内容核实：合入提交中的 `selfhost/tests/client_credential_restart.py`、`selfhost/tests/client_credential_restart.mjs`、`selfhost/tests/client-credential-restart-20261204.json` 与 `selfhost/chat/AUTH.md`，其 Git blob 哈希与被验候选完全一致。
- 回归证据：控制器合入返回 `regression: passed`、`checks: 1`；合入前独立回归为专项 PASS（5 阶段、14 次请求）与认证模块 15/15。合入树与候选的关键文件逐字节一致，故上述独立回归结果适用于合入范围。
- 核验时间：2026-12-04 23:20 CST。
- 最终结论：验收与合入均完成，结果 `accepted`。
