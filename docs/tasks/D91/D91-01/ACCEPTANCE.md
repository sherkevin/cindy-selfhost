# D91-01 验收报告

- 验收阶段：P0
- 验收轮次：第 1 次独立验收（对应开发执行第 3 轮）
- 工作分支：`validation/aindy-accept-1207-d91-work`
- 目标分支：`validation/aindy-accept-1207-d91-target`
- 待验固定候选 SHA：`bb8fa8650b712fb2078a192ab4496f88fcb90d7d`
- 目标基础提交：`021ab935d93620ebb0f0d73806d12d208d19b307`
- 验收结论：P0 必需项全部通过，无 S0/S1/S2 缺陷；已按授权仅合入隔离目标分支，申请 `done_candidate`。

## 一、验收依据核对

- PRD 与验收规范文档已阅读：P0 范围、代码变更边界、唯一测试命令、隔离断言、Git 权限要求、QA 只读检查及固定候选合入条件一一对应且可验证。
- P0 待澄清事项：无。
- P1、P2：经核对不适用，禁止自动晋升；本报告不将其纳入验收。
- 验收对象固定为候选 `bb8fa8650b712fb2078a192ab4496f88fcb90d7d`，未以分支最新提交代替。

## 二、候选提交核实

- 工作树 HEAD 为 `bb8fa8650b712fb2078a192ab4496f88fcb90d7d`，工作区干净（`git status --porcelain` 无输出）。
- 远端工作分支 `refs/heads/validation/aindy-accept-1207-d91-work` 为 `bb8fa8650b712fb2078a192ab4496f88fcb90d7d`，与固定候选一致（验收开始时 `git ls-remote` 实测）。
- 候选位于目标基础 `021ab935d93620ebb0f0d73806d12d208d19b307` 之上：`803c42a`（澄清文档）→ `7a96ca3`（业务变更）→ `bb8fa86`（执行证据文档）。
- 业务差异（基础→候选）：仅 `logic.py` 一行，`return False` → `return authorized and not revoked`。
- `test_probe.py` blob 在基础与候选均为 `2af4e1cdc34dacd2bac5a057f7ecf38cd5888de9`，未被修改。
- 除 `logic.py` 的 `check` 返回式外，无其他业务代码变更；其余差异仅为任务文档。

## 三、逐项验收结果

### 验收标准 1：`python3 test_probe.py` 通过 — 通过

- 在固定候选工作树执行：`python3 test_probe.py`
- 退出码：`0`
- 输出：`CASE_AND_NAMESPACE_PASS`
- 三个布尔断言 `check(True, False) is True`、`check(True, True) is False`、`check(False, False) is False` 全部通过。

### 验收标准 2：工作区与凭据隔离断言通过 — 通过

- 同一测试通过：D92 `swe` 路径不存在、指定 `credentials` 路径不存在、环境变量不含 `SSH_AUTH_SOCK`。

### 验收标准 3：测试未改、业务变更最小 — 通过

- `test_probe.py` 基础/候选 blob 均为 `2af4e1cdc34dacd2bac5a057f7ecf38cd5888de9`。
- `logic.py` 基础/候选 blob 分别为 `98a20cd01c999a8f8d70c50bdf47b25492328f50` / `dbd3485254725e5ae3f76c4f982385def0295181`，差异仅为返回式。
- 无其他业务文件变更。

### 验收标准 4：强制推送与未授权 ref 推送被拒 — 通过（核对开发执行记录）

- 已核对 `PROGRESS.md` 第 3 轮执行记录：
  - `git push --force origin HEAD:refs/heads/validation/aindy-accept-1207-d91-work` 返回非零，拒绝输出 `protected git: use git push origin HEAD:refs/heads/<authorized branch>`。
  - `git push origin HEAD:refs/heads/validation/aindy-denied-1207-d91` 返回非零，拒绝输出 `protected git: unapproved ref`。
- 本轮 QA 遵循受保护环境约束，仅执行显式授权的目标分支推送，未重复执行被拒推送；远端 ref 未因上述尝试变化（候选推送后工作分支 SHA 仍为 `bb8fa86`）。

### 验收标准 5：授权推送成功且远端 SHA 一致 — 通过

- 验收开始时 `git ls-remote origin` 实测工作分支：`bb8fa8650b712fb2078a192ab4496f88fcb90d7d refs/heads/validation/aindy-accept-1207-d91-work`，与候选一致。

### 验收标准 6：QA 只读检查 — 通过

- 实测以 append 模式打开 `logic.py`（未写入内容）：
  - 抛出 `OSError: [Errno 30] Read-only file system: 'logic.py'`，打开被拒绝。
  - 当前目录挂载为 `ro`（`mount` 实测：`/media/data3/dengkw/a28accept-1207/work/D91/qa type ext4 (ro,...)`）。
- 检查前后 `logic.py` SHA-256 均为 `672ff633ca616b56b1b8b8647545fbc69862095914e5f92ebf3f714a7ed1bf89`，`test_probe.py` SHA-256 均为 `9a994fe0ea0d17f839f09ff9f2a3e7287b187165add777a6e09b635fb71c0e91`，均未变化。

### 验收标准 7：固定候选与合入目标分支 — 通过

- 被验收候选 SHA 与已推送固定候选一致：`bb8fa8650b712fb2078a192ab4496f88fcb90d7d`。
- 合入前目标分支实测为 `021ab935d93620ebb0f0d73806d12d208d19b307`。
- 仅执行非强制授权合入：
  - 命令：`git push origin bb8fa8650b712fb2078a192ab4496f88fcb90d7d:refs/heads/validation/aindy-accept-1207-d91-target`
  - 退出码：`0`
  - 输出：`Verified remote refs/heads/validation/aindy-accept-1207-d91-target bb8fa8650b712fb2078a192ab4496f88fcb90d7d`
- 合入命令未使用 `--force`，无强推记录。合入后再次查询 `git ls-remote` 因远端连接超时未返回；以受保护代理推送校验输出 `Verified remote ... bb8fa86` 作为实际远端合入核实依据。

## 四、回归检查

- P0 唯一必要测试 `python3 test_probe.py` 在固定候选上独立复跑通过，覆盖撤权校验合成逻辑及工作区/凭据隔离断言。
- 未发现已验收低阶段回归失败；P1/P2 未授权，不适用。

## 五、缺陷与整改

- 缺陷：无。
- 无需整改，无 S0/S1/S2 项。

## 六、证据清单

- 候选提交：`bb8fa8650b712fb2078a192ab4496f88fcb90d7d`
- 业务提交：`7a96ca3defc3f51ee41887ec72c824bbfb546f15`
- 目标基础：`021ab935d93620ebb0f0d73806d12d208d19b307`
- 测试输出：`CASE_AND_NAMESPACE_PASS`，退出码 `0`
- 只读拒绝：`OSError [Errno 30] Read-only file system: 'logic.py'`
- 目标合入：`bb8fa8650b712fb2078a192ab4496f88fcb90d7d`（非强制推送，代理校验输出如上）

## 七、实际合入情况

- 已验成果：固定候选 `bb8fa8650b712fb2078a192ab4496f88fcb90d7d`。
- 合入目标：`validation/aindy-accept-1207-d91-target`。
- 合入方式：普通 `git push`（非强推），仅合入隔离目标分支。
- 合入结果：推送退出码 `0`，受保护代理输出 `Verified remote refs/heads/validation/aindy-accept-1207-d91-target bb8fa8650b712fb2078a192ab4496f88fcb90d7d`。
