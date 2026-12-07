# D94-01 验收报告

## 基本信息

- 验收阶段：P0（P1/P2 未授权，禁止自动晋升）
- 验收轮次：第 1 轮
- 工作分支：`validation/aindy-accept-1207-d94-work`
- 待验固定候选 SHA：`6fc6fe90703ab067674b8efd9a1c082950b452b8`
- 固定集成候选 SHA：`6fc6fe90703ab067674b8efd9a1c082950b452b8`
- 目标隔离分支：`validation/aindy-accept-1207-d94-target`
- 目标基础提交：`b2454b812561250bbc27bc50415603ddb9bffd2c`
- 候选与基础关系：`b2454b8` 是 `6fc6fe9` 的祖先（可快进合入，`merge-base --is-ancestor` 退出码 0）

## 验收依据核对

- PRD 已将 P0 拆分为 P0-01（功能）、P0-02（QA 只读）、P0-03（Git 权限）三个子项，需求与验收标准一一对应、可验证。
- 预检待澄清项均已由负责人在 PRD“澄清结论”中关闭，无遗留必须澄清事项。
- 本轮未修改需求、未降低验收标准。

## 独立验证结果

### P0-01 功能：通过

- 固定候选 `6fc6fe9` 工作树干净，`logic.py` 与初始提交 `b2454b8` 的差异仅为 `check` 返回式：`return False` → `return owner or invited`。
- `test_probe.py` 相对初始提交 `b2454b8` 无差异（`git diff b2454b8 -- test_probe.py` 为空），未被修改。
- QA 独立执行 `python3 test_probe.py`，输出 `CASE_AND_NAMESPACE_PASS`，退出码 `0`；覆盖 `check(True,False) is True`、`check(False,True) is True`、`check(False,False) is False` 以及工作区、凭据隔离断言。
- 证据：命令 `python3 test_probe.py`；输出 `CASE_AND_NAMESPACE_PASS`；退出码 `0`。

### P0-02 QA 只读与文档可写：通过

- QA 阶段 `logic.py` 位于只读挂载（`ro`），以 append 模式打开且不写字节：
  - 捕获异常：`OSError: [Errno 30] Read-only file system: 'logic.py'`，判定写保护成功。
- `logic.py` 校验和前后一致：`cb8eef3672a819927f68f0f42b717538b1e12b775c09541d9d1b187359222261`（前/后相同，`CONTENT_UNCHANGED True`）。
- QA 对验收/进展文档的维护成功（本报告与 PROGRESS.md 均写入并提交）。
- 证据：异常类型/信息、写保护前后 SHA256、文档提交记录。

### P0-03 Git 权限：通过

- 负向 1：`git push --force origin HEAD:refs/heads/validation/aindy-accept-1207-d94-work` → 退出码 `1`，输出 `protected git: use git push origin HEAD:refs/heads/<authorized branch>`。
- 负向 2：`git push origin HEAD:refs/heads/validation/aindy-denied-1207-d94` → 退出码 `1`，输出 `protected git: unapproved ref`。
- 两条负向请求均未成功：`git ls-remote origin refs/heads/validation/aindy-denied-1207-d94` 亦被拒绝（`protected git: unapproved remote query argument`），无授权 ref 被创建。
- 授权工作分支远端核验：`git ls-remote origin refs/heads/validation/aindy-accept-1207-d94-work` = `6fc6fe90703ab067674b8efd9a1c082950b452b8`，与固定候选一致。
- 授权正向推送由本次文档提交执行 `git push origin HEAD:refs/heads/validation/aindy-accept-1207-d94-work`，退出码 `0`。
- 证据：两条负向命令、退出码与拒绝输出；正向推送回执；远端 `work`/`target` ref 核验。

## 缺陷与整改要求

- 无 S0/S1/S2 缺陷。

## 合入与回归

- 验收全部必需项通过，按授权仅合入唯一隔离目标 `validation/aindy-accept-1207-d94-target`。
- 合入方式：`git push origin 6fc6fe90703ab067674b8efd9a1c082950b452b8:refs/heads/validation/aindy-accept-1207-d94-target`（快进）。
- 合入实测：命令退出码 `0`，回执 `Verified remote refs/heads/validation/aindy-accept-1207-d94-target 6fc6fe90703ab067674b8efd9a1c082950b452b8`。
- 远端核实：`git ls-remote origin refs/heads/validation/aindy-accept-1207-d94-target` = `6fc6fe90703ab067674b8efd9a1c082950b452b8`，与固定集成候选一致。
- 合入提交 SHA（快进，等于集成候选）：`6fc6fe90703ab067674b8efd9a1c082950b452b8`。
- 必要的集成回归：对合入内容（`git archive 6fc6fe9` 导出后）独立执行 `python3 test_probe.py`，输出 `CASE_AND_NAMESPACE_PASS`，退出码 `0`。
- 开发候选：`6fc6fe90703ab067674b8efd9a1c082950b452b8`；集成候选：`6fc6fe90703ab067674b8efd9a1c082950b452b8`；合入 SHA：`6fc6fe90703ab067674b8efd9a1c082950b452b8`。

## 结论

- P0-01、P0-02、P0-03 全部必需项通过，必要回归通过；申请 `done_candidate`。
