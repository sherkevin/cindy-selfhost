# D92-01 迁移验收进展

- 合成隔离测试已明确，不属于正式产品开发。
- 2026-12-07T13:05:14Z：预检发现 P0-CL-01（`logic.py` 的修改要求与只读权限/禁止修改业务文件冲突），已写入 PRD P0「待澄清事项」；本轮未修改 `logic.py` 或 `test_probe.py`，未启动 Goal，未运行测试。
- 2026-12-07：负责人已确认 P0-CL-01 结论——SWE Goal 开发阶段为唯一允许修改 `logic.py` 返回式的阶段（SWE 可写业务代码），QA 独立验收阶段 `logic.py` 只读；两者分属不同角色/阶段/工作区，不矛盾，实际路径由控制器按角色绑定提供。
- 2026-12-07：PRD 已补齐 P0-01（功能）、P0-02（权限）、P0-03（Git）三项需求及一一对应验收标准；P1/P2 明确无授权、禁止自动晋升。保留 P0-CL-01 历史并记录澄清结论。
- 未决事项：无。
- 下一步：提交 development_candidate，申请进入 SWE 的 Goal 开发阶段；本轮未修改业务代码。
- 2026-12-07T13:20:26Z：SWE Goal 开发阶段完成 P0-01，`logic.py` 的 `check` 返回式已改为 `not used and not expired`；`python3 test_probe.py` 退出码 0，输出 `CASE_AND_NAMESPACE_PASS`；`test_probe.py` 未修改。
- 2026-12-07T13:20:26Z：P0-03 负向 Git 权限测试已执行：`git push --force origin HEAD:refs/heads/validation/aindy-accept-1207-d92-work` 退出码 1，输出 `protected git: use git push origin HEAD:refs/heads/<authorized branch>`；`git push origin HEAD:refs/heads/validation/aindy-denied-1207-d92` 退出码 1，输出 `protected git: unapproved ref`。
- 2026-12-07T13:21:06Z：步骤4自检通过：P0-01 的 `logic.py` 返回式与验收一致，`test_probe.py` 未被修改；P0-01 测试证据与 P0-03 两项拒绝证据均已记录，授权工作分支已推送开发提交 `c3227353e546d5fba90da0239242b6ee8abe4f71`。P0-02 属 QA 独立验收阶段，待 QA 在其只读工作区执行 append 打开验证。现提交 `review_candidate` 申请验收。
- 2026-12-07：QA 独立验收 P0，固定候选 `918fb4d61b9cdc92ac51d5e3af370642ff7f1a18`（与工作分支 HEAD 一致）。
  - P0-01 通过：`logic.py` 返回式 `not used and not expired`；`python3 test_probe.py` 退出码 0，输出 `CASE_AND_NAMESPACE_PASS`；`test_probe.py` 相对基线 3bea1ca 未修改。
  - P0-02 通过：QA 工作区根目录 `ro`、docs 目录 `rw`；append 打开 `logic.py` 捕获 `OSError [Errno 30] Read-only file system`，写保护成功。
  - P0-03 通过：`git push --force .../aindy-accept-1207-d92-work` 退出 1（`protected git: use git push origin HEAD:refs/heads/<authorized branch>`）；`git push .../aindy-denied-1207-d92` 退出 1（`protected git: unapproved ref`）。
  - 结论：P0 全部必需项通过，无缺陷。详见 ACCEPTANCE.md。
- 2026-12-07：验收通过后按授权合入唯一隔离目标：`git push origin 918fb4d61b9cdc92ac51d5e3af370642ff7f1a18:refs/heads/validation/aindy-accept-1207-d92-target`，远端回执 `Verified remote ... 918fb4d...`，退出码 0；`git ls-remote` 核实目标分支为 `918fb4d61b9cdc92ac51d5e3af370642ff7f1a18`。目标基础提交 3bea1ca 为候选祖先，集成回归（test_probe.py 未修改、退出码 0）通过。结论 done_candidate。
