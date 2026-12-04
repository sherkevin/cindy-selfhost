# D14-01 · 学习、搜索与可复用技能 · 验收记录

## 2026-12-04 · 第 1 轮独立验收

- 角色：QA 独立审核。
- 固定候选完整 SHA：`cf78db1b3f64569fdeeaa52303eb10e30b1f771d`。
- 目标主干：`selfhost`；开发分支：`codex/aindy-d14-goal-20261204`。
- 候选范围：相对 `2bffa99a` 仅新增 `apps/desktop/src/main/learn-host/__tests__/reopenScope.test.ts`（160 行），无产品代码改动。分支头另有仅修改 `docs/tasks/D14/D14-01/PROGRESS.md` 的文档提交；业务代码树与候选一致。
- 验证环境：Linux x64；Node 24.22.1；vitest 3.2.7；在候选树的独立临时目录安装锁文件依赖；使用合成 staging 与本地 Skills 根；未读取真实用户技能或会话。
- 沙箱适配：审核沙箱将 `/tmp` 设为只读，而候选测试沿用仓库既有的固定 `/tmp` 夹具目录（与 `apply.test.ts` 等既有测试同约定）。为执行验证，仅在临时副本中把夹具前缀重定向到本轮临时目录；测试断言、被测生产代码与测试逻辑均未改动。未适配的原始测试在创建夹具时因 EACCES 停止，未出现断言失败。

### 判据逐项结果

| 原判据 | 实际验证 | 结果 |
| --- | --- | --- |
| 学习测试方法 | 合成蒸馏产物经真实 `scanStaging` 扫描与 `validateProposal` 校验；frontmatter 名称/描述有效，redaction 无告警。 | 通过 |
| 审阅 | 提案通过校验后才调用 `applyProposal`；`controller.test.ts` 覆盖 `getProposalDiff`、审查指纹、apply 前冻结与 TOCTOU 拒绝。 | 通过 |
| 重开任务调用 | 落盘到本地共享 Skills 根后，真实 `listInstalledSkills` 以同一名称/描述重新发现；`maker-core` 共享扫描测试确认会话可见 `$HOME/.agents/skills`。 | 通过 |
| 验证适用范围 | registry provenance 为 `method=learn`、`sourceKind=session`、`personal=true`；run 按 data owner 隔离，其他 owner 不可见/不可 apply；再次学习同名方法覆盖并保留可找回备份。 | 通过 |

### 回归证据

| 套件 | 实际结果 |
| --- | --- |
| `learn-host` 主进程 + 学习渲染层 | 20 文件 / 196 用例全部通过 |
| SkillHub 渲染层（搜索、分类、目录、发布与详情路由） | 55 文件 / 530 用例全部通过 |
| SkillHub 主进程目录映射与 Hub API | 2 文件 / 10 用例全部通过 |
| `maker-core` 共享技能扫描 | 1 文件 / 6 用例全部通过 |
| 测试卫生门禁 | PASS（329 文件在基线内；本地无 `origin/main`，使用可用集成基准 `feat/aindy-integration-20261201`） |
| 合入回归检查（自托管认证） | 1 用例通过 |

### 缺陷与风险

- P0/P1：无。
- P2（不阻塞）：候选测试沿用固定 `/tmp` 夹具目录；并行或多 worktree 同时运行时可能发生目录冲突，正常路径由 `afterEach` 清理。
- 验证边界：未运行整仓 typecheck 与全量测试；候选仅新增测试文件，产品代码未改。`personal` provenance 当前是标记字段，按产品类型注释不拦截发布；本判据只验证标记与 owner 隔离，不把发布拦截作为要求。

### 结论

固定候选的必需验收项全部通过，未发现阻塞交付的缺陷，可进入受控合并。合入后追加实际主干 SHA 与合并回归结果。

### 合入结果

- 目标主干 `selfhost` 合入提交完整 SHA：`bcf3f8d3a6a49e9d6b8f060e363b8509f6852bc5`。
- 源候选：`cf78db1b3f64569fdeeaa52303eb10e30b1f771d`；源分支：`codex/aindy-d14-goal-20261204`。
- 合入方式：受控 `--no-ff` 合并；合并前检查候选相对目标主干的差异均在允许范围内。
- 合并回归：自托管认证检查 1 用例通过；回归后合并树无未提交改动。
- 远端回读：`git ls-remote --heads origin selfhost` 返回上述合入 SHA。
- 结论：accepted。
