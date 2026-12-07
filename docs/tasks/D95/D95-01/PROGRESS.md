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
