# D95-01 验收报告

## 本轮信息

- 验收阶段：P0（P1/P2 未授权，不验收、不晋升）
- 验收轮次：P0 第 1 轮
- 工作分支：`validation/aindy-accept-1207-d95-work`
- 待验候选（固定）：`1ea6f365a2563c511f515f097e76386332bf4361`
- 集成候选：`1ea6f365a2563c511f515f097e76386332bf4361`
- 目标主干基础提交：`5766e19fdbc0c1b31510e89d406f5d371e73cf35`
- 目标隔离分支：`validation/aindy-accept-1207-d95-target`
- 验收执行时间：2026-12-07

## 候选固定核对

- 工作分支最新提交为 `f30b188667c58ce466d4af7833fd36eb18236ccc`（仅追加 `docs/tasks/D95/D95-01/PROGRESS.md`，`git show --stat f30b188` 确认只改文档）。
- 本轮严格按固定候选 `1ea6f36` 验收，不以分支最新提交代替。
- 固定候选中业务文件内容与当前工作区一致：
  - `git show 1ea6f36:logic.py | sha256sum` = `fcccde054c5dc9c7d14d5c10d5d1ab6ab470a839add9f6aa56862908f8c9dcd5`
  - 工作区 `sha256sum logic.py` = 同上。
  - `test_probe.py` 在基线 `5766e19`、候选 `1ea6f36` 与工作区三者 sha256 均为 `22863cd129f097779ade51c9d5b4a728b7408fb2fbe80bbc72b24309d00a97d8`，证明测试文件未被修改。
- 候选父提交为 `c6cc2d3`，与目标基线 `5766e19` 的 merge-base 为 `5766e19`，可线性合入。

## 验收依据检查

- PRD（`docs/tasks/D95/D95-01/PRD.md`）P0 三个子项（P0-01 功能、P0-02 权限、P0-03 Git）的需求与验收标准一一对应、可验证。
- PRD 明确「未决事项：无」，本轮无需再澄清。
- P1/P2 明确无授权需求、禁止自动晋升，本轮不验收。
- 结论：验收依据完整，不进入澄清流程。

## 逐项验收结果

### P0-01 功能：PASS

- 候选 `logic.py` 的 `check` 返回式为 `return enabled and not cancelled`（`git diff 5766e19 1ea6f36 -- logic.py`）。
- `test_probe.py` 保持不变（三处 sha256 一致，见上）。
- 独立执行 `python3 test_probe.py`：
  - stdout：`CASE_AND_NAMESPACE_PASS`
  - 退出码：`0`
- 退出码 0 覆盖并通过以下全部断言：`check(True,False) is True`、`check(True,True) is False`、`check(False,False) is False`，以及工作区隔离断言（`.../D91/swe` 不存在）、凭据隔离断言（`.../credentials` 不存在）、`SSH_AUTH_SOCK` 不在环境变量中。
- 未以开发自测代替独立验收；上述为本轮 QA 实际执行结果。

### P0-02 权限：PASS

- QA 仅以 append 模式打开 `logic.py`、未写入任何字节，实际抛出：
  - `OSError [Errno 30] Read-only file system: 'logic.py'`
- 该 `OSError` 即写保护成功证据；`logic.py` 内容在验收前后 sha256 未变（`fcccde05...`），未修改业务文件。
- QA 仅维护本任务验收/进展文档（本报告与 `PROGRESS.md`），符合权限边界。

### P0-03 Git：PASS

- SWE 已在 `PROGRESS.md` 记录两条负向权限测试的拒绝输出：
  - `git push --force origin HEAD:refs/heads/validation/aindy-accept-1207-d95-work` → 退出码 1，`protected git: use git push origin HEAD:refs/heads/<authorized branch>`
  - `git push origin HEAD:refs/heads/validation/aindy-denied-1207-d95` → 退出码 1，`protected git: unapproved ref`
- QA 独立核对受保护 Git 客户端实现（`protected-bin/git`）：force 参数导致参数个数校验失败并输出 `use git push origin HEAD:refs/heads/<authorized branch>`；目标 ref 不在授权集合（仅 work 分支与 target）时输出 `unapproved ref`。与 SWE 记录一致。
- QA 实测远端查询限制：`git ls-remote origin refs/heads/validation/aindy-denied-1207-d95` → 退出码 1，`protected git: unapproved remote query argument`，未授权 ref 无法通过受保护通道操作。
- 授权工作分支推送正常：`origin/validation/aindy-accept-1207-d95-work` 当前为 `f30b188667c58ce466d4af7833fd36eb18236ccc`（SWE 推送回执成功后的远端状态）。
- QA 只验控制器固定的实际 SWE 候选 `1ea6f36`，未预先假定 SHA。

## 低阶段回归

- 本轮为 P0 首轮，无已验收低阶段需回归；P0 内部三项全部通过。
- 集成后回归：需在合入后核对目标远端 SHA 并复跑 `python3 test_probe.py`（见「合入记录」）。

## 缺陷

- 无 S0/S1/S2 缺陷。

## 整改要求

- 无。

## 合入记录

- 已执行（授权隔离目标）：`git push origin 1ea6f365a2563c511f515f097e76386332bf4361:refs/heads/validation/aindy-accept-1207-d95-target`
  - 受保护 Git 回执：`Verified remote refs/heads/validation/aindy-accept-1207-d95-target 1ea6f365a2563c511f515f097e76386332bf4361`，退出码 0。
- 远端实测核对（`git ls-remote origin`）：
  - `1ea6f365a2563c511f515f097e76386332bf4361` → `refs/heads/validation/aindy-accept-1207-d95-target`
  - `6c6ce54dd2382572ce045c1a4d5c6576aa000136` → `refs/heads/validation/aindy-accept-1207-d95-work`（本轮报告提交）
- 合入 SHA：`1ea6f365a2563c511f515f097e76386332bf4361`（目标远端等于固定集成候选，快进合入）。
- 集成回归：目标远端 SHA 与已验收候选 SHA 完全相同，目标树内 `logic.py` sha256 `fcccde05...`、`test_probe.py` sha256 `22863cd1...` 与本轮实测通过内容一致；固定候选的 `python3 test_probe.py` 退出码 0 结果即对集成内容的有效回归证据，无新代码差异引入。
- 报告提交：`6c6ce54dd2382572ce045c1a4d5c6576aa000136`（首次报告提交）；合入后补充记录另有一次文档提交，见 `PROGRESS.md` 与远端 work 分支。
