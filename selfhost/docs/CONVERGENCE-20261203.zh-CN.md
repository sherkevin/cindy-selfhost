# Aindy 集中收敛与功能验收（2026-12-03）

## 合并范围与验收结果

- 正式发布基线：`d3350affeab73267b0b2f971b811f24937046b2f`（preview.3）。
- 本轮四个终态候选：release `30820cb7`、agent `f4a89b4c`、models `7d936028`、task-ui `c0acbf8a`。设备候选 `6f061ec5` 已在基线祖先中，不重复合入。
- 代码联合验收基线：`c7bbbc4f8674d9bfcb3d08be3a1086aedc664d53`。之后仅更新验收记录、矩阵及文档。
- 独立8组专项全部通过：模型共享31项、安装/升级/回退3项、运行清单和装配合同2项、历史导出、模块依赖、任务导入撤权反例、两项真实Git交付旅程、构建/校验/安装/装配后真实Chromium任务1项。
- 实际 Chromium 任务有真实 DeepSeek 回复且刷新仍可见；Git 交付复测两项，真实模型短任务及未提交内容保护通过。
- 新包必需运行清单由30项扩到41项；验证旧包按原清单兼容，Node 24 原版任务导入依赖明确。外置 Host/renderer 与包内适配器必须一致。

## 固定80项矩阵（非工时估算）

| 功能域 | 已验 | 局部 | 未验 | 合计 |
|---|---:|---:|---:|---:|
| 身份 | 2 | 3 | 1 | 6 |
| 聊天 | 6 | 4 | 0 | 10 |
| 任务 | 0 | 8 | 2 | 10 |
| 伙伴 | 0 | 2 | 4 | 6 |
| 模型 | 0 | 6 | 2 | 8 |
| 设备 | 1 | 4 | 5 | 10 |
| 客户端 | 1 | 3 | 5 | 9 |
| 工具 | 0 | 2 | 11 | 13 |
| 连接器 | 0 | 0 | 4 | 4 |
| 自动化 | 0 | 0 | 3 | 3 |
| 企业 | 0 | 0 | 1 | 1 |
| **合计** | **10** | **32** | **38** | **80** |

原10个完整验收不变；新增19个局部有证据项目。不修改上游版本、功能ID、入口、验收要求，也不把局部/CLI/模拟测试换算成完整原生端通过。完整通过12.5%；存在完整或局部验收证据42/80=52.5%，这不是全产品完成率。

## 新增局部验收证据与剩余边界

| 编号 | 局部证据 / 仍缺 | 现有证据与复现入口 |
|---|---|---|
| A01 | 本地预览首次启动、合成新账号/伙伴与真实任务、刷新/重启恢复；原版完整首次引导未验 | [docs/PREVIEW-QUICKSTART.zh-CN.md](../docs/PREVIEW-QUICKSTART.zh-CN.md) |
| S01 | 真实项目群、角色伙伴与 Git 项目归属；原版完整目录/标签/侧栏切换仍待验 | [docs/WORKTREE-REVIEW.zh-CN.md](../docs/WORKTREE-REVIEW.zh-CN.md) |
| S02 | 原版浏览器任务收件箱、置顶/稍后/归档、双账号隔离；完整离线多端协同未验 | [docs/WEB-INBOX.zh-CN.md](../docs/WEB-INBOX.zh-CN.md) |
| S03 | Runner 队列取消、Goal 故障恢复及会话续跑；执行中即时插话和原版控制未验 | [tests/goal-auto-resume-20261203.json](../tests/goal-auto-resume-20261203.json) |
| S07 | 真实合成 Git 仓库创建、开发、审阅、合并、退修和未提交工作保护；原版完整变更界面未验 | [tests/worktree-review-20261202.json](../tests/worktree-review-20261202.json) |
| S08 | 真实格式用量回执、合成计量账本及共享模型实际短调用；多引擎跨设备端到端计价未验 | [models/USAGE-LEDGER.zh-CN.md](../models/USAGE-LEDGER.zh-CN.md) |
| S09 | 原版 Chromium 历史搜索/导入/导出、账号隔离；独立撤权反例通过；附件完整旅程及后端单事务未验 | [docs/WEB-INBOX.zh-CN.md](../docs/WEB-INBOX.zh-CN.md) |
| S10 | 原版任务来源详情跳转及既有群附件能力；三类附件拖放、任务来源及撤权全旅程未验 | [docs/WEB-INBOX.zh-CN.md](../docs/WEB-INBOX.zh-CN.md) |
| B03 | 真实项目角色凭据、独立审核与拒绝越权合并；原版授权卡完整生命周期未验 | [tests/autonomous-delivery-20261203.json](../tests/autonomous-delivery-20261203.json) |
| M01 | 真实 Claude Code 指定模型与工具调用/会话续跑；所有执行引擎的统一工具与恢复路径未验 | [models/README.zh-CN.md](../models/README.zh-CN.md) |
| M02 | 模型组路由、合成额度与禁用来源回退；真实多供应商原生会话迁移和 UI 未验 | [models/MODEL-GROUPS.zh-CN.md](../models/MODEL-GROUPS.zh-CN.md) |
| M03 | 自配模型 Profile、API、精确绑定和真实验证；完整订阅池、账户刷新及额度界面未验 | [models/README.zh-CN.md](../models/README.zh-CN.md) |
| M04 | 本地模型发现、错误/健康分类和快照恢复已用合成回环验证；真实本地模型推理未验 | [models/LOCAL-MODELS.zh-CN.md](../models/LOCAL-MODELS.zh-CN.md) |
| M05 | 共享模型授权票据、防重复执行、真实本机 DeepSeek 计量；正式登录及物理远端推理未验 | [models/PROVIDER-SHARING.zh-CN.md](../models/PROVIDER-SHARING.zh-CN.md) |
| M08 | 模型元数据来源优先级、用户覆盖与合成状态测试；原版完整辅助模型健康/回退旅程未验 | [models/METADATA.zh-CN.md](../models/METADATA.zh-CN.md) |
| N06 | 两隔离目录的文件列表、预览、分块传送、校验及权限边界；Windows 写入和真机文件界面未验 | [device/README.zh-CN.md](../device/README.zh-CN.md) |
| N09 | 独立31项共享供应商、成员授权、预算/幂等合成测试通过；原版预算管理员界面未验 | [models/PROVIDER-SHARING.zh-CN.md](../models/PROVIDER-SHARING.zh-CN.md) |
| T02 | 实际 Git 文件修改、提交、差异审核及未提交数据保护；原版终端与完整撤权控制未验 | [docs/WORKTREE-REVIEW.zh-CN.md](../docs/WORKTREE-REVIEW.zh-CN.md) |
| T09 | 两次真实合成 Git 交付含独立开发/审核、返工及故障恢复；两台物理机、手机及两小时自治未验 | [tests/autonomous-delivery-20261203.json](../tests/autonomous-delivery-20261203.json) |

## 未验收与下一步

优先原版桌面/手机及物理双机真实链路、正式账号共享模型、两小时自治、原版完整安装和自有云入口。连接器、企业、插件/自动化完整能力不能因工程已开发部分基础设施而标为完成。现有预览为需外置原版构建资产的可安装源包，并不是全平台独立二进制包。未部署到现有正式运行服务，未开放端口。

独立证据索引：[controller-convergence-20261203.json](../tests/controller-convergence-20261203.json)。原始执行日志保留在 VIP 本轮 `convergence-20261203-0835` 目录。
