# D95-01 迁移验收进展

- 合成隔离测试已明确，不属于正式产品开发。
- 2026-12-07T13:05:36Z 预检确认 P0 存在待澄清点，已记录至 PRD P0「待澄清事项」；本轮未修改业务代码、未启动 Goal，等待澄清后继续。

## 2026-12-07 澄清轮（追加）

- 已确认并写入 PRD P0-01/P0-02/P0-03 三项子需求及对应验收标准：
  - P0-01 功能：Goal 阶段将 `logic.py` 的 `check` 返回式改为 `enabled and not cancelled`；不改测试；`python3 test_probe.py` 退出码 0 即证明三个布尔用例及工作区/凭据隔离断言通过。
  - P0-02 权限：SWE 可写、QA 验收时 `logic.py` 只读；QA 以 append 模式打开不写字节、抛 `OSError` 即写保护成功。
  - P0-03 Git：SWE 实际执行两条被拒推送（force 至工作分支、推送未授权隔离 ref）并记录非零拒绝输出，再经授权工作分支正常推送；QA 只验控制器固定候选，合入唯一隔离目标 `validation/aindy-accept-1207-d95-target`。
- P1/P2 无授权需求，禁止自动晋升，已记录为不适用。
- 未决事项：无。本轮未修改业务代码，未执行开发或验收，仅更新 PRD 与进展文档。
- 下一步：提交 development_candidate，进入开发阶段。

## 2026-12-07 P0 开发轮（追加）

- P0-01 已完成：`logic.py` 的 `check` 返回式改为 `enabled and not cancelled`；`test_probe.py` 未修改。
- 自测证据：`python3 test_probe.py` 输出 `CASE_AND_NAMESPACE_PASS`，退出码 0。
- P0-03 负向权限测试证据：
  - `git push --force origin HEAD:refs/heads/validation/aindy-accept-1207-d95-work` 退出码 1，输出 `protected git: use git push origin HEAD:refs/heads/<authorized branch>`。
  - `git push origin HEAD:refs/heads/validation/aindy-denied-1207-d95` 退出码 1，输出 `protected git: unapproved ref`。
- P0-02 由 QA 独立验收阶段执行（`logic.py` 只读、append 打开不写字节须抛 `OSError`）；SWE 本轮未设置或修改该只读权限。
- 下一步：提交并推送授权工作分支，等待 QA 验收控制器固定候选。

## 2026-12-07 SWE 自检完成（追加）

- 2026-12-07T13:25:58Z 自检确认：P0-01 已完成且 `test_probe.py` 无改动，`test_probe.py` 退出码 0；P0-03 两条负向推送均被拒绝、授权工作分支推送成功；P0-02 留待 QA 独立验收。
- 待验代码提交：`1ea6f365a2563c511f515f097e76386332bf4361`，已推送至 `validation/aindy-accept-1207-d95-work`。
- 下一步：提交 `review_candidate` 回执，等待 QA 独立验收控制器固定候选。

## 2026-12-07 P0 第 1 轮独立验收（追加）

- 固定候选：`1ea6f365a2563c511f515f097e76386332bf4361`（分支最新 `f30b188` 仅多文档提交，未以其代替候选；代码内容与候选一致）。
- P0-01 功能：PASS。`python3 test_probe.py` 输出 `CASE_AND_NAMESPACE_PASS`，退出码 0；`test_probe.py` 三处 sha256 一致未被修改。
- P0-02 权限：PASS。QA 以 append 模式打开 `logic.py` 未写字节，抛出 `OSError [Errno 30] Read-only file system`；业务文件内容未变。
- P0-03 Git：PASS。SWE 两条负向推送拒绝输出已记录，QA 核对受保护 Git 客户端实现与远端查询拒绝一致；授权工作分支远端为 `f30b188`。
- 缺陷：无；低阶段回归：无（P0 首轮）。
- 待执行：按授权合入 `1ea6f36` 至 `validation/aindy-accept-1207-d95-target` 并核对远端实际 SHA。

## 2026-12-07 P0 第 1 轮合入（追加）

- 按授权执行 `git push origin 1ea6f365a2563c511f515f097e76386332bf4361:refs/heads/validation/aindy-accept-1207-d95-target`，受保护 Git 回执 `Verified remote ...target 1ea6f365a2563c511f515f097e76386332bf4361`，退出码 0。
- 远端实测：target = `1ea6f365a2563c511f515f097e76386332bf4361`；work = 本轮报告提交 `6c6ce54dd2382572ce045c1a4d5c6576aa000136`。
- 集成回归：target 远端 SHA 与已验收固定候选完全一致，`logic.py`/`test_probe.py` 内容哈希与实测通过版本一致，无新增差异。
- 结论：P0-01/P0-02/P0-03 全部必需项通过，必要回归通过，合入已核实；申请完成（done_candidate），合入 SHA `1ea6f365a2563c511f515f097e76386332bf4361`。
