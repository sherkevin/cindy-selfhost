# D08-04 · 私聊、跨设备云伙伴与历史

需求基线为 Cindy v0.1.150。

## 一、任务需求

- 功能目标：私聊、跨设备云伙伴与历史。
- 实际使用入口：从两端打开同一伙伴私聊。
- 适用与测试条件：自有身份与设备同步服务。
- 本任务边界：仅完成本行原始验收范围；相邻功能仍按各自编号验收。

## 二、前置条件

D08-01→D08-02 建立真实跨机基础，再权限、跨设备私聊、设置/任务迁移与云伙伴。真实双机安全授权仍未取得，不得绕过；新功能需审计与批准。

## 三、验收标准

原矩阵完整判据（保持原文）：

私聊与群时间线分开，另一端可续聊并看见最新回复

实际验证必须覆盖上述条件；原矩阵明确允许模拟的场景可使用受控夹具，其余不得以模拟替代规定的实际验证。涉及权限、错误及恢复时保留实际反例和结果。

## 迁移时的直接依赖

前置任务为 D08-01、D08-02。后续变动见[完成情况](PROGRESS.md)。


## 2026-12-05 用户确认：第三批分阶段需求与 Cindy 原版对齐

**优先级只决定实现先后，后续功能仍须完成；不得取消原需求、降低完整验收或把阶段成果标为整项已完成。**

- P0：跨显示客户端打开同一伙伴私聊，读取原机器的同一主会话并续聊；使用固定主人与伙伴 actor 组合的云端私聊房间，私聊、群聊分别存储，消息导入按来源 ID 幂等去重。在线走远程原机，离线显示已同步的可见对话，不自动改变执行机。原完整验收仍为另一端续聊看到最新回复、私聊与群时间线隔离。
- 核对 Windows、VIP 及获准显示端：切换显示端前后伙伴 ID、homeDeviceId、原 canonical Session ID、消息与执行状态保持一致；原主机仅收到一次请求。手机/其他桌面安装与登录不创建第二个伙伴或原任务会话。未完成前置 D08-01、D08-02。

**统一身份与运行模型（本次用户澄清，按原版 1:1 复刻）：** 伙伴归属于账号，伙伴 ID、名称、角色属性/SOUL/规则、长期记忆与能力引用身份稳定；每个伙伴有一台可选主力电脑 homeDeviceId，不同伙伴可在不同机器并行工作。执行主机、伙伴稳定身份、云端对话身份、主机本地 canonical Session / 引擎会话、显示端分别建模，禁止将客户端设备 ID 当执行主机 ID。
- 仅切换桌面/Web/手机显示端：不修改 homeDeviceId，不新建或迁移执行 Session，不复制、重跑或重置任务；经获准 device-link/自有同步服务读取与操作原机器的同一会话，历史和运行状态一致。主力电脑离线时显示云端已同步可见消息，默认不自动接管。
- 用户显式切换主力电脑：同一伙伴 ID、角色、长期记忆及云端私聊房间不变。目标机创建或恢复本地 canonical Session，导入已同步的用户可见历史，以持久交接重建模型上下文，不重放旧请求。目标机已有健康 canonical Session 时复用，缺失/损坏时新建/修复；不把“换机器”解释为无条件新建 Session ID 或清空用户可见聊天。
- 资料与权限边界：云端保存伙伴资料、记忆、规则、自有技能、自动化定义和可见消息/最终回复及原版允许随行的附件/回复产物。完整工具轨迹、思考、工作目录和项目文件、机器本地模型连接及凭据不自动迁移；能力引用保留，不可用明确提示，目标机按其默认模型及本地权限档工作，不复制登录或供应商凭据。
- 主力电脑是唯一新执行领取者。原机在线时按原版交出规则检查运行中/资料未同步等条件，拒绝不安全交出；离线显式接管经比较原归属并防冲突，旧机恢复后降级、停止领取及伙伴自动化，不重放旧请求。原版离线误判时已在运行的一轮可能完成并留在旧机，本期按原版边界提示并留证，不承诺强制跨机器搬移正在运行的进程。


### Cindy 原版核对依据（固定源码快照）

- [云端伙伴：同一伙伴、主力电脑与切换](https://github.com/sherkevin/cindy-selfhost/blob/44b81b5b23ea225689f91365d2a2c8f17b3715bf/docs/product-rules/cloud-companions.md)，尤其 §1、§2、§3.1、§4、§6。
- [会话与聊天原版帮助](https://github.com/sherkevin/cindy-selfhost/blob/44b81b5b23ea225689f91365d2a2c8f17b3715bf/apps/desktop/help-knowledge/sessions-and-chat.md)：普通会话本机保存，跨设备使用 My devices 远程查看和控制，不自动复制。
- [materialize.ts:445–485](https://github.com/sherkevin/cindy-selfhost/blob/44b81b5b23ea225689f91365d2a2c8f17b3715bf/apps/desktop/src/main/companion-cloud/materialize.ts#L445-L485)：目标机 ensureCanonicalSession、导入云端历史、重建上下文成功后解除降级。
- [botCanonicalSessionEnsure.ts](https://github.com/sherkevin/cindy-selfhost/blob/44b81b5b23ea225689f91365d2a2c8f17b3715bf/apps/desktop/src/main/maker-ipc/botCanonicalSessionEnsure.ts)：健康的 canonical Session 不替换，缺失或损坏才创建/修复。
- [runtime.ts](https://github.com/sherkevin/cindy-selfhost/blob/44b81b5b23ea225689f91365d2a2c8f17b3715bf/apps/desktop/src/main/companion-cloud/runtime.ts)：homeDeviceId + expectedHomeDeviceId 比较更新，旧机停止领取；[twoDevices.harness.test.ts](https://github.com/sherkevin/cindy-selfhost/blob/44b81b5b23ea225689f91365d2a2c8f17b3715bf/apps/desktop/src/main/companion-cloud/__tests__/twoDevices.harness.test.ts) 是原版双设备、记忆及单安装归属测试参考。

本次为源码与产品规则静态核对，不等于 Aindy 或原版的真实双机验收。工程师须按以下新增判据实测，保留原完整验收。


本次仅确认需求和优先级，未实际启动开发或完成验收。前置任务完成后按现行规范转待开发；工程师自行解决普通技术问题，遇实际外部阻碍再记录证据退回待澄清。
