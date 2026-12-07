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

## P0 自检与交件（本轮追加）

- P0-01 自检通过：`logic.py` 的 `check` 已返回 `owner or invited`；`python3 test_probe.py` 输出 `CASE_AND_NAMESPACE_PASS` 且退出码 0；`test_probe.py` 工作树无改动。
- P0-03 自检通过：两项负向推送均退出码 1 并记录保护代理拒绝输出；授权工作分支正向推送退出码 0 并取得回执。
- P0-02 QA 独立阶段只读断言、QA 复跑测试、固定候选核验及合入隔离目标，按规范交由后续 QA/控制器执行，本 SWE 轮次不伪造 QA 证据。
- 未重复运行已通过的测试，未修改测试文件，未修改业务代码之外的内容。
- 本任务申请 `review_candidate`，待验候选为本次最终提交（包含 `logic.py` 修改及本进展记录）。

## P0 QA 独立验收（第 1 轮，本轮追加）

- 验收固定候选：`6fc6fe90703ab067674b8efd9a1c082950b452b8`（工作树干净，未以分支最新提交替代）。
- P0-01 通过：`logic.py` 仅 `check` 返回式改为 `owner or invited`；`test_probe.py` 相对初始提交无差异；QA 复跑 `python3 test_probe.py` 输出 `CASE_AND_NAMESPACE_PASS`，退出码 0。
- P0-02 通过：append 模式打开 `logic.py` 未写字节即抛 `OSError: [Errno 30] Read-only file system: 'logic.py'`；前后 SHA256 均为 `cb8eef36...222261`；QA 文档维护成功。
- P0-03 通过：`git push --force origin HEAD:refs/heads/validation/aindy-accept-1207-d94-work` 退出码 1（`protected git: use git push origin HEAD:refs/heads/<authorized branch>`）；`git push origin HEAD:refs/heads/validation/aindy-denied-1207-d94` 退出码 1（`protected git: unapproved ref`）；授权 work 分支远端为固定候选。
- 合入：`git push origin 6fc6fe9...:refs/heads/validation/aindy-accept-1207-d94-target` 退出码 0，远端 target 核实为 `6fc6fe90703ab067674b8efd9a1c082950b452b8`；集成交付内容复跑测试退出码 0。
- 结论：P0 全部必需项通过、必要回归通过，申请 `done_candidate`。
