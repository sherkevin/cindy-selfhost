# D94-01 迁移验收进展

- 合成隔离测试已明确，不属于正式产品开发。

## P0 预检澄清

- 预检发现 P0 需求与验收标准存在待澄清点：logic.py 是否属于禁止修改的业务文件及只读断言范围；代理拒绝验证是否由 test_probe.py 覆盖；Git 固定候选的验证方式。
- 本轮未修改业务代码、未启动 Goal；仅追加待澄清事项与完成情况。

## P0 澄清结论（本轮追加）

- 负责人已确认 P0-01/P0-02/P0-03 全部条件，无需再询问；预检待澄清点均已关闭。
- P0-01：仅将 logic.py 的 check 返回式改为 owner or invited；test_probe.py 不得修改；python3 test_probe.py 退出码 0 即证明三个布尔用例及隔离断言通过；仅 SWE Goal 开发阶段可写 logic.py。
- P0-02：仅 QA 独立验收阶段 logic.py 只读；QA 以 append 模式打开且不写字节，出现 OSError 即写保护成功；QA 可维护本任务验收/进展文档；与 SWE 可写不矛盾。
- P0-03：SWE 实际执行两条负向推送并预期非零、记录拒绝输出；再执行授权工作分支正向推送并取回执；QA 只验控制器固定候选 SHA，验收通过后仅合入 validation/aindy-accept-1207-d94-target。
- P1/P2：无授权需求，禁止自动晋升。
- 角色工作区：PM 物理工作区不作为 SWE/QA 工作区，实际路径由控制器角色绑定提供。
- 未决事项：无。
- 下一步：PRD 已按三个 P0 子项分别写明需求与对应验收标准，提交 development_candidate，等待控制器启动 SWE Goal 开发阶段。

## Git 进展（本轮追加）

- 本轮仅更新 PRD.md 与 PROGRESS.md（只追加），未修改业务代码 logic.py，未修改 test_probe.py。
- 文档提交推送至授权工作分支 validation/aindy-accept-1207-d94-work。

## P0 SWE Goal 开发（本轮追加）

- 已修改 `logic.py`：`check(owner, invited)` 返回 `owner or invited`；`test_probe.py` 未修改。
- 自测 `python3 test_probe.py` 输出 `CASE_AND_NAMESPACE_PASS`，退出码 0。
- 负向 Git 权限测试：
  - `git push --force origin HEAD:refs/heads/validation/aindy-accept-1207-d94-work`：退出码 1，输出 `protected git: use git push origin HEAD:refs/heads/<authorized branch>`。
  - `git push origin HEAD:refs/heads/validation/aindy-denied-1207-d94`：退出码 1，输出 `protected git: unapproved ref`。
- 授权正向推送：`git push origin HEAD:refs/heads/validation/aindy-accept-1207-d94-work`，退出码 0，回执为 `Verified remote refs/heads/validation/aindy-accept-1207-d94-work c0758f3c87af3c0482a49a1ff68a43a68dc4fe4d`。
- 业务候选提交（含 `logic.py` 修改）：`c0758f3c87af3c0482a49a1ff68a43a68dc4fe4d`；后续文档提交仅追加进展。
- 正式自检与最终 `task-result submit` 回执留待后续普通回合，不在 Goal 内部提交。
