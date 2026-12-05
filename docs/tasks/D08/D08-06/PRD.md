# D08-06 · 任务迁移与远程交互

需求基线为 Cindy v0.1.150。

## 一、任务需求

- 功能目标：任务迁移与远程交互。
- 实际使用入口：迁移任务到另一电脑。
- 适用与测试条件：两台有授权的设备。
- 本任务边界：仅完成本行原始验收范围；相邻功能仍按各自编号验收。

## 二、前置条件

D08-01→D08-02 建立真实跨机基础，再权限、跨设备私聊、设置/任务迁移与云伙伴。真实双机安全授权仍未取得，不得绕过；新功能需审计与批准。

## 三、验收标准

原矩阵完整判据（保持原文）：

迁移后续聊与查看结果，原端失联或迁移失败时可定位权威任务

实际验证必须覆盖上述条件；原矩阵明确允许模拟的场景可使用受控夹具，其余不得以模拟替代规定的实际验证。涉及权限、错误及恢复时保留实际反例和结果。

## 迁移时的直接依赖

前置任务为 D08-01、D08-02。后续变动见[完成情况](PROGRESS.md)。


## 2026-12-05 用户确认：第三批分阶段需求与 Cindy 原版对齐

**优先级只决定实现先后，后续功能仍须完成；不得取消原需求、降低完整验收或把阶段成果标为整项已完成。**

- P0：远程打开、查看和控制原任务，原执行主机、Session、工作目录及任务身份不变。
- P1：普通任务的跨电脑复制，按 Cindy 原版 [同机移动与跨电脑复制任务](https://github.com/sherkevin/cindy-selfhost/blob/44b81b5b23ea225689f91365d2a2c8f17b3715bf/docs/product-rules/task-device-migration.md) 复刻：同机移动仍走原任务；跨机“复制到其他电脑”产生独立副本、新目标 Session ID 及独立工作目录，原任务保留运行权和历史，不转移自动化、Goal、共享及渠道绑定，不自动启动新模型回合。核对复制快照、上下文、附件、文件完整性、目标模型/权限、失败重试与来源/副本清楚标识；不把复制说成原 Session 无缝搬迁。
- 伙伴更换主力电脑不是普通任务复制，使用 D08-07 的独立交出/接管机制，保持唯一伙伴身份并在目标机建立或恢复本地会话、导入历史、重建上下文；不复制出第二个同名伙伴。普通任务复制可合法存在两个独立任务，避免同一个伙伴或原调度任务被重复领取。
- 保留原第三节完整验收：迁移/复制后可续聊查看结果，原端失联或复制失败时可定位源任务和已确认的目标副本，保持权威状态，不静默删除原数据。未完成前置 D08-01、D08-02。

### Cindy 原版核对依据（固定源码快照）

- [云端伙伴：同一伙伴、主力电脑与切换](https://github.com/sherkevin/cindy-selfhost/blob/44b81b5b23ea225689f91365d2a2c8f17b3715bf/docs/product-rules/cloud-companions.md)，尤其 §1、§2、§3.1、§4、§6。
- [会话与聊天原版帮助](https://github.com/sherkevin/cindy-selfhost/blob/44b81b5b23ea225689f91365d2a2c8f17b3715bf/apps/desktop/help-knowledge/sessions-and-chat.md)：普通会话本机保存，跨设备使用 My devices 远程查看和控制，不自动复制。
- [materialize.ts:445–485](https://github.com/sherkevin/cindy-selfhost/blob/44b81b5b23ea225689f91365d2a2c8f17b3715bf/apps/desktop/src/main/companion-cloud/materialize.ts#L445-L485)：目标机 ensureCanonicalSession、导入云端历史、重建上下文成功后解除降级。
- [botCanonicalSessionEnsure.ts](https://github.com/sherkevin/cindy-selfhost/blob/44b81b5b23ea225689f91365d2a2c8f17b3715bf/apps/desktop/src/main/maker-ipc/botCanonicalSessionEnsure.ts)：健康的 canonical Session 不替换，缺失或损坏才创建/修复。
- [runtime.ts](https://github.com/sherkevin/cindy-selfhost/blob/44b81b5b23ea225689f91365d2a2c8f17b3715bf/apps/desktop/src/main/companion-cloud/runtime.ts)：homeDeviceId + expectedHomeDeviceId 比较更新，旧机停止领取；[twoDevices.harness.test.ts](https://github.com/sherkevin/cindy-selfhost/blob/44b81b5b23ea225689f91365d2a2c8f17b3715bf/apps/desktop/src/main/companion-cloud/__tests__/twoDevices.harness.test.ts) 是原版双设备、记忆及单安装归属测试参考。

本次为源码与产品规则静态核对，不等于 Aindy 或原版的真实双机验收。工程师须按以下新增判据实测，保留原完整验收。


本次仅确认需求和优先级，未实际启动开发或完成验收。前置任务完成后按现行规范转待开发；工程师自行解决普通技术问题，遇实际外部阻碍再记录证据退回待澄清。
