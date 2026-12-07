# D07-04 · 共享任务与邀请协作 · 完成情况

## 2026-12-04 · 迁移摘要

- 历史状态为待澄清。共享任务仍缺完整交付证明。
- 待必要条件核实后再评估，前置清空不自动开工。
- 没有未完成的直接前置任务。
- 沿用[原始需求与验收标准](PRD.md)，局部验证不改变完整验收条件。


## 2026-12-04 · 第二批需求澄清

- 确认私有任务、分享链接、邀请、只读/协作权限、撤销及过期。现有候选先审计，完整四态待实测。
- 后续需求与完整验收标准保留，阶段完成不是整项完成。
- 当前状态：待开发，本次只完成需求澄清，未启动开发或完成验收。


## 2026-12-06 · V2.8 迁移检查点（非生产）

- 原状态：待开发；迁移候选状态：P0 待开发。
- 原 PRD/进展/验收固定来源均保留。
- 当前前置：无。
- 旧 Git 进展保留为证据检查点；新版完成情况迁移为唯一在线文档，生产启用前由控制器完成同步验收。

## 2026-12-07 · P0 开发与定向自测（非生产）

- 实现范围：共享任务邀请增加明确的 `read` / `collaborate` 两级访客权限；邀请可设有效期，房主可主动撤销未使用邀请；房主可在成员列表中把访客在只读与可协作之间切换。旧数据缺少权限字段时按原协作行为读取，旧服务端不传新字段时客户端沿用原邀请形状。
- 权限边界：只读访客只放行 `history.read`、`events.subscribe`、`attachment.read`、`file.read`；发送消息、上传附件、写文件、停止 Agent、回答任务内确认均拒绝为 `read-only`。Agent/模型/工作目录/插件/归档/导出等仍仅房主可操作。撤销成员或关闭共享后，访客详情、列表、设备连接和旧邀请均失效。
- 服务端：`packages/device-link-sharing/src/sharedTasks.ts` 增加邀请权限、到期时间、撤销记录、成员权限变更与事务内二次校验；自建 Agent-Net 中转路由增加邀请权限/有效期、邀请撤销和成员权限接口。
- 客户端：`@cindy/device-link` 快照解析与操作授权识别只读访客；桌面 Host 命令、账户 API、SharedTaskDialog 接入权限选择、成员权限切换和到期提示；新增错误码与兼容映射。旧 Device Link/账户分享服务仍使用原邀请形状，不向不支持的服务发送新字段。
- 自测命令与结果：`node --experimental-strip-types --experimental-transform-types --loader /tmp/ts-loader2.mjs --test selfhost/tests/shared_task_acceptance.mjs` 实际执行 9 项全部通过（0 失败），覆盖默认私有、只读、协作、邀请过期、邀请撤销、成员移除、显式关闭和房主离线关闭；同一测试文件在具备 `tsx` 的验收环境可用 `node --import tsx --test selfhost/tests/shared_task_acceptance.mjs` 复跑。
- 已新增/更新的回归入口：`selfhost/tests/shared_task_acceptance.mjs`、`packages/device-link/src/__tests__/sharedTask.test.ts`、`packages/device-link/src/__tests__/sharedTaskApi.test.ts`、`packages/agent-net-relay/src/__tests__/relay.integration.test.ts`、桌面 Host/兼容性测试。工作区没有 `node_modules`、`tsx`、`vitest` 与可用网络，因此本目录未能执行这些 TypeScript/Electron 套件；不把上述定向脚本结果替代完整四态黑盒验收。
- 状态：P0 代码候选待验收。仍需在获准测试环境用房主、访客和自有中转完成两端实际入口联调，并核实正式合入；在此之前不标记整项完成。

## 2026-12-07 · 自建中转处理器验收补记（非生产）

- 新增 `selfhost/tests/shared_task_relay_acceptance.mjs`，直接驱动真实 `createAgentNetSharing.handle`（自建 Agent-Net 中转的分享权威）与内存持久层，使用房主、访客、非成员三个合成账号。
- 实际结果：`node --experimental-strip-types --experimental-transform-types --loader /tmp/ts-loader2.mjs selfhost/tests/shared_task_relay_acceptance.mjs` 通过，覆盖 `create / invite / join / read / setPermission / revoke / expire / remove / close` 九条路由；非成员读取被拒、只读访客不能自行提权、撤销/移除/关闭后旧邀请和访问均失效。验收环境可用 `node --import tsx selfhost/tests/shared_task_relay_acceptance.mjs` 复跑。
- `selfhost/parity/features.tsv` 的 S05 证据登记为 `tests/shared_task_acceptance.mjs;tests/shared_task_relay_acceptance.mjs`，状态仍为局部：完整四态仍需在获准测试环境通过房主、访客和自有中转的实际产品入口联调，并在正式合入后才计本级完成。
