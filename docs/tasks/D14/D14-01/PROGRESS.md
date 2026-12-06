# D14-01 · 学习、搜索与可复用技能 · 完成情况

## 2026-12-04 · 迁移摘要

- 历史状态为待开发。尚无完整验收记录。
- 核对已有实现和测试，再补齐尚未通过的验收项。
- 没有未完成的直接前置任务。
- 沿用[原始需求与验收标准](PRD.md)，局部验证不改变完整验收条件。

## 2026-12-04 · 开发候选

- 结论：学习、搜索与可复用技能（入口：学习入口与 SkillHub）的原始验收范围已实现，并有可复跑的自动化证据；本轮为开发候选，待独立审核。
- 范围：仅 T05 / D14-01。上游参考入口 `apps/desktop/src/main/learn-host`（Cindy v0.1.150）。相邻 D14 任务仍按各自编号验收，本记录不改变其条件。
- 新增专项测试：`apps/desktop/src/main/learn-host/__tests__/reopenScope.test.ts`，用真实 staging 扫描、提案校验、`applyProposal` 落盘与本地技能清单 `listInstalledSkills` 重新发现，串起「学习 → 审阅 → 重开任务调用 → 适用范围」：
  - 蒸馏产物通过提案校验（frontmatter 名称、redaction 无告警）后落盘到本地技能根，并以同一名称/描述被重新发现；
  - registry 记录的 provenance 固定 `method=learn`、`personal=true`、来源 `sourceKind=session`（含会话证据即个人上下文）；
  - 再次学习同名方法时覆盖并保留可找回的旧版备份（改进本地资产）。
- 回归证据（Node v24.22.1、vitest 3.2.7，均在本仓 `apps/desktop` 下运行）：
  - `vitest run src/main/learn-host/__tests__ src/renderer/features/learn`：20 文件 / 196 用例全部通过（含新增 2 用例），覆盖状态机 collecting→distilling→awaiting-review→applied、审阅 diff 与指纹门、账户/owner 隔离、会话来源与 hub 来源。
  - `vitest run src/renderer/features/skillhub`：55 文件 / 530 用例全部通过，覆盖 SkillHub 搜索/分类/目录、安装目标、发布与详情路由。
  - `vitest run src/main/skillhub/__tests__/infoMapping.test.ts src/main/skillhub/__tests__/hubApi.test.ts`：10 用例通过（目录映射与 Hub API 拉取）。
  - `node scripts/check-test-hygiene.mjs`：PASS（329 文件在基线内）。
- 环境说明（如实记录，非本任务代码缺陷）：`src/main/skillhub/__tests__/marketService.test.ts` 在本沙箱于 import 阶段挂起（依赖 electron/registry 初始化），多次尝试（默认/forks/threads 池、清理临时目录后）均在收集阶段超时；该文件本轮未改动，用户可见的搜索/目录行为已由 Renderer SkillHub 套件覆盖。
- 关键决策：PRD 判据指向学习流程本身。learn-host 状态机 + 落盘 + 本地清单端到端覆盖了「学到可复用技能、审阅后才安装、重开任务可调用、范围（personal/owner）正确」，未新增远程 channel 或数据库 schema。
- 剩余工作：独立审核（D14-qa）按固定候选复核；本记录不含合入或发布结论。
- 候选完整 SHA：`cf78db1b3f64569fdeeaa52303eb10e30b1f771d`。

## 2026-12-04 · 独立验收（第 1 轮）

- 固定候选 `cf78db1b3f64569fdeeaa52303eb10e30b1f771d` 的必需验收项通过，未发现 P0/P1；验收明细见 [验收报告](ACCEPTANCE.md)。
- 实际回归：学习主进程与渲染层 196/196，SkillHub 渲染层 530/530，SkillHub 主进程 10/10，maker-core 共享扫描 6/6，测试卫生门禁 PASS（329 文件）。
- 沙箱适配：审核环境 `/tmp` 只读，仅在临时副本重定向测试夹具路径；断言与生产代码未改。
- 下一步：通过 task-result publish 发布文档，随后执行受控合并并追加主干 SHA 与合并回归。

## 2026-12-04 · 合入完成

- 固定候选 `cf78db1b3f64569fdeeaa52303eb10e30b1f771d` 已合并到 `selfhost`，合入提交 `bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5`。
- 合并回归通过（1/1），远端主干回读与合入 SHA 一致。
- 验收结论：accepted；详见 [验收报告](ACCEPTANCE.md)。


## 2026-12-06 · V2.8 迁移检查点（非生产）

- 原状态：已完成；迁移候选状态：P0 已完成。
- 原 PRD/进展/验收固定来源均保留。
- 当前前置：无。
- P0 证据：原完整验收记录与正式主干证据已核对；正式主干 bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5。仅迁移有效历史证据，不宣称本次执行新产品测试，未获得 P1/P2 验收。
- https://github.com/sherkevin/cindy-selfhost/blob/aced1b78a25aaab0c1c397c5e84cf4a39d49c68a/docs/tasks/D14/D14-01/ACCEPTANCE.md
- 旧 Git 进展保留为证据检查点；新版完成情况迁移为唯一在线文档，生产启用前由控制器完成同步验收。
