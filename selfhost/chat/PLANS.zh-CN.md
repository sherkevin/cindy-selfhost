# 群计划

群计划把「群里交办一件大事」拆成按顺序执行的步骤，每一步由一位伙伴完成。计划不是另一套执行系统：开始一步只是入队一条普通执行，所以领取、90 秒租约、停止与结算规则完全一致。

## 客户端怎么用

固定 v0.1.150 的移动端和桌面端都不会自己创建计划，但都会读计划、显示请求消息上的计划卡，并调用自己的 `actPlan` 发起动作。客户端读取的是：

- `GET /v1/conversations/{id}/plans`：开放中的计划优先，最近更新的在前，最多 50 条；`?ids=a,b` 按编号读已关闭的计划（消息里的计划卡刷新时用这个）。
- 消息内容中的 `{"type":"card","namespace":"cindy.plan","schemaRevision":1,"data":{"planId":"…"},"fallback":"1. Builder: Build\n2. Reviewer: Review"}`，消息对象另有 `planId`，客户端据此把卡片连到计划。
- 计划视图中的 `activeExecution`、`steps[].resultMessageId`，以及 `kind`（本服务只产生 `work`）；客户端用 `creator_id`、成员角色和房间状态自己算出 `canManage`/`canStop`，服务端只给事实。

动作走 `POST /v1/conversations/{id}/plans/{planId}`，请求体必须带 `operationId`、`expectedRevision` 和 `action`；`remove`、`reassign` 另带从 0 开始的 `position`，`reassign` 还带 `botId`。

## 创建

```
POST /v1/conversations/{id}/plans
{"operationId":"…","sourceMessageId":"…","organizerId":"…","request":"…",
 "steps":[{"botId":"…","task":"Build"},{"botId":"…","task":"Review"}]}
```

- 只有人类成员能创建，直聊房间不行，归档或解散的房间不行。
- `sourceMessageId` 必须属于本群、未删除、不是系统消息；同一个请求消息只能有一个计划，重复创建返回 `409 PLAN_EXISTS`。
- 一个群同时只有一张未结束的安排（`proposed`/`running`/`waiting`）。自己未开始的卡可以被新请求替换，旧卡变 `superseded`；已开始或等待中的安排必须先 `stop` 或做完，别人的 `proposed` 卡也不能被替换，这些情况返回 `409 PLAN_OPEN`。
- 组织者和每一步的伙伴都必须是已加入本群的伙伴；被撤权（`bot-access=none`）的伙伴不能开始新的步骤。
- 请求文本 1–8000 字符，步骤 1–6 个，每个任务 1–2000 字符。

## 安排前的暂存

桌面端发「安排分工」请求时，先发消息、再让用户决定怎么分，所以它带 `deferExecution: true`：

```
POST /v1/conversations/{id}/messages
{"operationId":"…","text":"…","mentions":["…"],"deferExecution":true}
```

消息照常入库、照常显示，但不会唤醒任何伙伴，也不发起代答。之后有两条路：

- 建计划：`POST /conversations/{id}/plans` 成功后，这条请求归计划所有。
- 不建计划：`POST /v1/conversations/{id}/messages/{messageId}/continue` 放开请求，按普通消息规则唤醒被点名伙伴（无人点名则进入代答）。

两分钟是服务端的兜底：固定版本里 `deferExecution` 只是把执行推迟两分钟，所以规划器崩溃、电脑退出或用户中途放弃时，下一条到达服务端的请求会把超时的暂存按普通消息放开，消息不会永久搁置；已经建了计划的请求在超时后也只消费暂存、不额外唤醒。

暂存只对群有效，直聊返回 `400 UNSUPPORTED_CAPABILITY`。只有消息作者或群主/管理员能放开（否则 `403 ROLE_REQUIRED`）；普通消息调用返回 `409 NOT_DEFERRED`；重复放开是幂等的，不会产生第二轮执行。已经建了计划的请求再放开，也只消费暂存、不额外唤醒。

## 状态与动作

计划状态：`proposed`（待开始）、`running`（某一步执行中）、`waiting`（等创建者决定）、`done`、`stopped`、`dismissed`、`superseded`（被同群新安排替换）。
步骤状态：`pending`、`running`、`done`、`failed`。

| 动作 | 允许的计划状态 | 结果 |
| --- | --- | --- |
| `start` | `proposed` | 第 0 步入队，计划 `running` |
| `continue` | `waiting` 且当前步 `done` | 下一步入队，计划 `running` |
| `retry` | `waiting` 且当前步 `failed` | 当前步重新入队；复用该步原有的执行行，`epoch` 加一 |
| `remove` | `proposed` 且至少两步 | 删除一步并重排位置，刷新卡片 |
| `reassign` | `proposed`；或 `waiting` 且该步 `pending`/`failed` | 换一位仍在群里的伙伴，刷新卡片 |
| `dismiss` | `proposed` | 关闭为 `dismissed` |
| `stop` | 任一开放状态 | 关闭为 `stopped`，并取消当前执行 |
| `skip` | 不提供 | 交还发言权的计划（talk）才有跳过；本服务返回 `409 PLAN_CLOSED` |

执行完成时，服务把该步记为 `done`、记下结果消息，并把计划转为 `waiting`；最后一步完成则转 `done`。执行失败或被取消时该步记为 `failed`，计划回到 `waiting`，等待重试或重新指派。运行端失联、执行被租约结算、伙伴被移出群或撤权，都会走到同一个失败等待状态，计划不会卡在 `running`。

## 权限与并发

- `stop` 只能由计划的创建者执行。停计划会连带停掉别人伙伴的当前一轮，所以群主或管理员身份也不够。
- 其他动作允许创建者，或本群的群主/管理员。
- 每个动作都要求 `expectedRevision` 等于当前修订；不匹配返回 `409 REVISION_CONFLICT`，`error.details.revision` 给出当前值，冲突的动作不产生任何副作用。
- 每次状态变化都递增修订，并发出 `plan.changed` 事件（作用域为 `conversation:{room}`），其他客户端据此刷新卡片和计划窗。

## 停止计划与停止执行

`stop` 先关闭计划，再处理当前执行：排队中的直接 `cancelled`；在途的变 `stopping`，与 [停止一次运行](STOP-CONTROL.zh-CN.md) 相同——心跳得到停止信号，迟到的完成被拒，执行端收尾或租约到期后结算。先关计划保证结算回来的失败不会再打开步骤。

归档、解散群会把所有开放计划关闭为 `stopped`；之后即使执行端回写，也不会改变步骤状态。

## 原版客户端实测

固定 v0.1.150 未修改的移动端 `chatServerClient.ts`，用它自己的 `load`、`actPlan`、`stop` 走真实 HTTPS 与 SQLite，75 次实际请求，其中计划读取 12 次、创建与动作 10 次：

1. 读取群页：请求消息上出现 `kind: "plan"` 的卡片，`planId` 与计划一致，计划窗显示两步和两位伙伴，`canManage`、`canStop` 为真。
2. `actPlan(start)`：第 0 步成为可领取执行，`plan_id`、`plan_step` 正确；执行端领取并完成后，计划 `waiting`，页面出现该步答案。
3. `actPlan(continue)`：第 1 步由另一位伙伴领取并完成，计划 `done`，`chatGroupView` 不再返回开放计划。
4. `remove` 删除一步、`reassign` 换伙伴，卡片 fallback 同步更新；`dismiss` 关闭未开始的计划。
5. 打开并开始另一个计划后，客户端的 `stop(room, 'stop-all')` 先发出计划 `stop`：计划变 `stopped`，执行变 `stopping`；执行端 `cancel` 后结算为 `cancelled`。
6. `?ids=` 仍能读回已停止的计划，供卡片刷新。

复跑：仓库根执行
`python selfhost/tests/upstream_plans.py --upstream <v0.1.150 源码 checkout> --workspace <data3 可写目录> --node <node> --esbuild <esbuild>`。
[脚本](../tests/upstream_plans.py) · [场景](../tests/upstream_plans.mjs)

后端契约测试是 `test_plans.py`（14 项），覆盖创建与卡片、两步完成、失败重试复用执行、仅创建者能停、排队停止、移除/重派限制、成员被移出、权限与修订校验、归档关闭、暂存请求只放开一次、暂存被计划消费后不再产生普通执行、超时暂存按普通消息回退、一张未结束安排与 `superseded`，以及旧库升级：只有 `(bot, source)` 唯一键的执行表在启动时重建为 `(bot, source, plan, plan_step)`，原有执行行保留、外键检查为空。

## 边界

- 没有 talk 计划与跳过：本服务不提供「轮流发言」的群能力，固定客户端也不会为工作型计划发 `skip`。
- 没有计划评论消息（`POST /plans/{id}/messages`）、没有带模型的规划器。
- `deferExecution` 与 `/messages/{id}/continue` 已有后端契约测试，但还没有用桌面端原生客户端跑过这条路径；桌面计划窗口本身也未验。
- 没有真实双引擎并行执行、返工审核与人工验收；执行端是合成执行器，只验证协议、状态与租约，不验证模型质量。
- 矩阵 C07 因此仍是「局部」：计划、顺序分工、失败重试和停止已有，真实多引擎协作与验收标准未验。
