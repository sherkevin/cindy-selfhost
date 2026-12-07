# D02-01 · 伙伴创建、角色、头像、导入与归档 · 完成情况

## 2026-12-04 · 迁移摘要

- 历史状态为待验收。伙伴资料及导入、归档已交候选，自测 23 项通过，初审和复审通过。尚待集成回归和正式合入。
- 按原标准复核待验候选及其正式合入情况。
- 没有未完成的直接前置任务。
- 沿用[原始需求与验收标准](PRD.md)，局部验证不改变完整验收条件。


## 2026-12-06 · V2.8 迁移检查点（非生产）

- 原状态：待验收；迁移候选状态：P0 待验收。
- 原 PRD/进展/验收固定来源均保留。
- 当前前置：无。
- 原候选仍须绑定固定提交、独立验收及正式合入；不得重派已停止/在途未核实运行。
- 旧 Git 进展保留为证据检查点；新版完成情况迁移为唯一在线文档，生产启用前由控制器完成同步验收。

## 2026-12-06 · 固定历史候选迁移

- 原候选 e34dc7e70099df6c49caa23685b2bb4f076f05b5；原共同基线 e411f7aefc9d5f4860a86d52513a494f954f388c；精确补丁 SHA-256 5dc43ace979d5da58455b403ed93895e3343a239a2d7b45c594a1f44d828225a。两份历史候选已实际在正式基线 bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5 上无冲突恢复，业务文件与隔离回归工作区字节一致。
- 实际 Python 回归：test_capability_authorization、test_partner_history、test_delivery、test_milestones、test_discussion_parity，30/30 通过，206.880秒。日志 SHA-256 9f6bded904e403bbebc00ae418f0d846189a2470b337d3777470d63e590e053c；VIP 原件 /media/data3/dengkw/acceptance/aindy-v21-SNDX2lTd/control-v28/evidence/candidate-recovery/d02-combined-regression.log。该回归不是新版本全量 UI 验收。
- 历史初审和复审通过，保留[完整原审核](https://github.com/sherkevin/cindy-selfhost/blob/5b3a617cf8c4a2936a52667523f67594264455b0/selfhost/docs/task-management-v1.1/acceptance/D02-01.md)。仍需当前组合候选的独立验收与集成回归。
- 两项候选共用 D02 工作分支。正式合入门禁必须保持关闭，直到两项当前版本均由独立 QA 核实、重新固定报告与候选身份。不得仅凭一项审核通过合入另一项代码。

## 2026-12-07 · P0 第 1 轮独立验收（候选 bf8d9686）

- 固定候选：`bf8d9686de575d5aacdab22b366040b83f6f317a`；目标基础：`bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5`；目标主干：`selfhost`；工作分支：`sop/aindy-v28-d02-20261206`。
- 结果：P0 **未完成独立验收**，申请澄清/外部协助；未合入，`selfhost` 未改动。
- 阻塞原因：本 QA 工作区没有 `aiohttp`、`pip`、网络、Chromium、`node_modules`/`tsx` 和 `/home/dengkw/.local/bin/claude`；原版 B01 harness 的 `preview init` 即失败，原规定 UI/HTTP 验收无法执行。开发者证据绑定旧候选 `4517e3f8` 且所列路径不存在；`PROGRESS.md` 引用的 30/30 回归日志也不存在且未覆盖 `test_runtime_partner_convergence`。
- 已实际执行的部分独立检查均通过：Python 候选模块 AST/语法、`node --check`、数据层创建/改名/头像/角色/归档恢复/同 actor 重导入/第二账号拒绝探针、Host 适配器 mock 探针。详见 [ACCEPTANCE.md](ACCEPTANCE.md) 与 [evidence/README.md](evidence/README.md)。
- 截止本轮静态审查未定位到可整改的 S0/S1 代码缺陷，故不退回开发；需提供可执行测试环境或绑定当前候选的完整证据，并确认 D02-02 合并门禁后再恢复验收。正式合入保持关闭。
