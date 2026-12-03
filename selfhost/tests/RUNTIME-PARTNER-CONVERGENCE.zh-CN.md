# 任务运行与伙伴权限收敛（preview.5）

基线：`f1607711`（`selfhost-v0.1.0-preview.5`）。本轮只收敛已经局部实现的任务运行/伙伴权限能力，重点是 S03、B01、B03、C10；不启动未开工功能，不扩展未验项目，不改 `apps/host`、`apps/web`、正式服务或真实数据。真实两小时自治由总控独立测试。

## 实际修复

**退役伙伴仍可被派活（B01 的真实缺口）。** 复查发现 `actors.disabled=1` 只拦截伙伴自己发消息，未拦截队列：退役伙伴仍会被点名入队，runner 仍可领取；计划步骤也可启动。最小修复：

- 退役时（`disabled` 由假变真）在同一个事务里取消该伙伴在各群的 `queued/running/stopping/needs_input` 执行；恢复沿用同一个 actor、成员关系、资料和历史。
- `work_queue.enqueue`、`_eligible`、`next_job` 过滤退役伙伴；计划步骤 `enqueue_plan` 返回 `409 BOT_DISABLED`；项目派单 `Supervisor.dispatch` 拒绝退役伙伴。
- 未改动授权/角色模型，未新增表或接口。

## 原始验收条件与实际结果

| 项 | 原始条件 | 实际结果 | 证据 | 仍未覆盖/边界 |
|---|---|---|---|---|
| S03 | 暂停、插话、恢复、停止后重开；状态与执行结果一致 | 聊天控制与真实 text runner 已支持 pause/resume（见[执行器控制](EXECUTOR-TOOL-CONVERGENCE.zh-CN.md)）：暂停在回合边界生效，已产出的付费答案保存在 runner job 行，恢复后才发到群里；停止时丢弃，重启后同一任务可续。插话：运行中计划补充同一个 `group_work` 在回合后以 `epoch+1` 再跑一轮，第一轮答案保留、`note_message_ids` 记录补充。停止：排队/在途停止、心跳 `stopping`、迟到答案 409、旧 `runEpoch` 409。停止后新需求产生新执行；服务重启后计划、补充、执行结果仍在 | `test_runtime_partner_convergence.RuntimeControlConvergence`；`test_work_control` 7 项、`test_plans` 18 项回归 | 桌面/手机按钮 UI 仍属原版客户端；本服务验证控制协议与真实执行器行为 |
| B01 | 创建命名伙伴、更换角色、头像、归档及恢复，保留身份关联 | 创建/改名/预设头像；群角色 member→admin→member；退役取消队列并拒绝新任务/计划/派单；恢复后同一 actor id、同一 externalId 重新登记、成员关系/角色/资料/历史不变；另一账号不能改名、退役或改角色 | 新模块 `PartnerIdentityConvergence`；`test_companion_home`、`test_contract` 回归 | 原版桌面伙伴目录导入 UI、SOUL/IM 导入属于其他席；本服务验证 chat 身份与 `externalId` 关联 |
| B03 | 允许、拒绝、过期、撤销后重试；群内可见结果与权限一致 | 服务 reviewer grant 允许/拒绝审核；`expires=0` 后 401、撤销后 401，新 grant 重试成功；人类 reviewer 允许，outsider 404、reader 403、其他项目 404；任务页/review 页对项目 reader 可见且状态 completed | 新模块 `ProjectAuthorizationConvergence`；`test_supervisor` 回归 | 原版插件授权卡的桌面渲染/插件 OAuth 生命周期不在本服务；本服务验证项目角色凭据与审核生命周期 |
| C10 | 群主、成员、只聊天伙伴权限；切换并撤权后重试；个人代答与伙伴本人回复区分；消息及卡片归属 | 成员切换伙伴 `chat→none→chat`：撤权取消排队、重提名不产生执行，恢复后新执行 `access_mode=chat`；个人代答消息带 `maskAttribution`（本人+伙伴），伙伴本人回复无该归属；群昵称不改账号名/历史；计划卡绑定源消息与 `planId`，只有创建者可停止，另一成员 403；另一账号不能改别人名片 | 新模块 `GroupPermissionConvergence`；`test_member_cards`、`test_personal_mask`、`test_bot_access`、`test_group_members` 回归 | 原版桌面/手机群设置 UI、公共群 Cindy 助手不在本服务（上游边界）；本服务验证成员/伙伴/代答/卡片协议 |

## 复跑

```sh
cd selfhost/chat
python -m unittest -v test_runtime_partner_convergence
python -m unittest -v test_companion_home test_work_control test_plans test_bot_access test_member_cards test_personal_mask
python -m unittest -v test_supervisor test_group_management test_group_members test_contract
```

实跑：新模块当前 **6/6 通过（55.798 秒）**（新增 pause 竞态、暂停中撤权、授权范围/批量/确认插话）；历史回归 64/64 与 23/23 见 `verify/tmp/t20-*`，本轮定向回归见[执行器控制](EXECUTOR-TOOL-CONVERGENCE.zh-CN.md)。

## 仍需其他席/总控处理

- 原版 Desktop/Mobile 的本地任务运行时 pause/resume 与授权卡/插件 UI（apps/host、apps/web 及原版前端）。
- 物理双机、手机端、真实耐久与两小时自治（总控 C07/T09）。
- 真实供应商额度、真实账号/凭据与正式部署；本模块只用 data3 合成账号和本地 SQLite。
- 不将本次局部验收升级 80 矩阵中任何未验项，不发布。
