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
- `sourceMessageId` 必须属于本群、未删除、不是系统消息；同一个请求消息只能有一个计划，重复创建返回 `409 PLAN_EXISTS`；已经放开（继续或取消）的暂存请求不能再建计划，返回 `409 PLAN_CLOSED`，迟到的安排结果不会复活。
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

两分钟是服务端的兜底：固定版本里 `deferExecution` 只是把执行推迟两分钟，所以规划器崩溃、电脑退出或用户中途放弃时，下一条到达服务端的请求会把超时的暂存按普通消息放开，消息不会永久搁置；已经建了计划的请求在超时后也只消费暂存、不额外唤醒。声明 `groupDiscussionParity` 后（见 [讨论协议补全](DISCUSSION-PARITY.zh-CN.md)），桌面端在停止判断、被新消息顶替或明确分工失败时会调用 `POST /messages/{id}/cancel-planning` 立即取消挂起，消息保留在时间线里；两分钟兜底只留给桌面崩溃或退出、始终没有发取消的情况。

暂存只对群有效，直聊返回 `400 UNSUPPORTED_CAPABILITY`。只有消息作者或群主/管理员能放开（否则 `403 ROLE_REQUIRED`）；普通消息调用返回 `409 NOT_DEFERRED`；重复放开是幂等的，不会产生第二轮执行。已经建了计划的请求再放开，也只消费暂存、不额外唤醒。

## 补充话与返工

在回复模式不是「只有被 @ 的回答」的群里，计划进行中用户补一句没有点名的话，桌面端发到这里：

```
POST /v1/conversations/{id}/plans/{planId}/messages
{"operationId":"…","content":[{"type":"text","text":"…"}],"mentions":[],"deferExecution":false}
```

这句话和普通消息一样进时间线、算已读、参与提及接管，但**不唤醒其他伙伴**，也不会发起代答：它属于计划正在做的那一步。它只对当前步骤的伙伴有意义，所以服务端不按群消息规则分发。

- 只能对 `running` 或 `waiting` 的计划补充；`proposed` 阶段走普通消息路由，已关闭的计划返回 `409 PLAN_CLOSED`。
- 创建者，或本群群主/管理员可以补充；`deferExecution: true` 在这里没有意义，返回 `400 INVALID_PARAMS`。
- 计划视图的 `note_message_ids` 按时间顺序列出该计划的全部补充消息；桌面端据此把补充带入当前步骤的上下文。
- **运行中补充**：不打断当前回合。该步执行完成后，服务把同一份答案记为结果，然后复用同一步、同一执行行再跑一轮（`epoch` 加一），执行端读到新消息后在同一步继续；这一轮完成后才转 `waiting`。第一轮的答案保留在时间线里。
- **等待中补充**：用户是在说「刚才那步做得不对/还要加东西」，服务立即把当前步重新入队（同样的执行行与 `epoch` 加一），计划回到 `running`；完成后仍转 `waiting`，用户再决定 `continue` 还是停止。
- 补充到达时执行还没被领取（`queued`），就不算「回合中补充」：这一轮会自然读到它，完成后直接进 `waiting`，不会白跑一轮。

回复模式前提：固定桌面端只在回复模式不是「只有被 @ 的回答」的群里把无点名的补充话发到计划路由（`bot-group-chat.md` §4.0、§7.4）；`mentioned` 群里它按普通消息处理——既不该唤醒别人，也不该触发返工。本服务现在支持两种模式，新群默认 `all`，「大家都可以接话」（见 [回复模式](RESPONSE-MODES.zh-CN.md)），所以这条闭环在默认设置下即可到达；切到 `mentioned` 后桌面端不会选择这条路由。

## 状态与动作

计划状态：`proposed`（待开始）、`running`（某一步执行中）、`waiting`（等创建者决定）、`done`、`stopped`、`dismissed`、`superseded`（被同群新安排替换）。
步骤状态：`pending`、`running`、`done`、`failed`。

| 动作 | 允许的计划状态 | 结果 |
| --- | --- | --- |
| `start` | `proposed` | 第 0 步入队，计划 `running` |
| `continue` | `waiting` 且当前步 `done`（talk 计划也接受 `skipped`） | 下一步入队，计划 `running` |
| `retry` | `waiting` 且当前步 `failed` | 当前步重新入队；复用该步原有的执行行，`epoch` 加一 |
| `remove` | `proposed` 且至少两步 | 删除一步并重排位置，刷新卡片 |
| `reassign` | `proposed`；或 `waiting` 且该步 `pending`/`failed` | 换一位仍在群里的伙伴，刷新卡片 |
| `dismiss` | `proposed` | 关闭为 `dismissed` |
| `stop` | 任一开放状态 | 关闭为 `stopped`，并取消当前执行 |
| `skip` | `running`/`waiting` 的 talk 计划 | 跳过未来 `pending` 步或仍为 `queued` 的当前步；只允许该步伙伴的主人，工作型计划仍返回 `409 PLAN_CLOSED`。见 [讨论队列跳过](OWNED-QUEUE-SKIP.zh-CN.md) |

执行完成时，服务把该步记为 `done`、记下结果消息，并把计划转为 `waiting`；最后一步完成则转 `done`。执行失败或被取消时该步记为 `failed`，计划回到 `waiting`，等待重试或重新指派。运行端失联、执行被租约结算、伙伴被移出群或撤权，都会走到同一个失败等待状态，计划不会卡在 `running`。

## 权限与并发

- `stop` 只能由计划的创建者执行。停计划会连带停掉别人伙伴的当前一轮，所以群主或管理员身份也不够。
- 其他动作允许创建者，或本群的群主/管理员；`skip` 例外，只允许该步骤伙伴的主人，群管理身份不放行。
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

后端契约测试是 `test_plans.py`（18 项），覆盖创建与卡片、两步完成、失败重试复用执行、仅创建者能停、排队停止、移除/重派限制、成员被移出、权限与修订校验、归档关闭、暂存请求只放开一次、暂存被计划消费后不再产生普通执行、超时暂存按普通消息回退、一张未结束安排与 `superseded`、运行中补充在回合后同一步继续、领取前补充不重跑、等待中补充立即返工、补充的权限与状态校验，以及旧库升级：只有 `(bot, source)` 唯一键的执行表在启动时重建为 `(bot, source, plan, plan_step)`，原有执行行保留、外键检查为空。

## 边界

- talk 计划只在 `AINDY_SINGLE_SPEAKER=1` 时出现，跳过也只对 talk 计划开放；工作型计划收到 `skip` 仍返回 `409`。固定客户端不会为工作型计划发 `skip`。
- 没有带模型的规划器：谁做什么由创建者给出或客户端自己决定。
- `deferExecution` 与 `/messages/{id}/continue` 已有后端契约测试，但还没有用桌面端原生客户端跑过这条路径；计划补充消息（`POST /plans/{id}/messages`）也只有后端测试，桌面计划窗口与它的补话入口未验。回复模式已支持 `all`/`mentioned`，新群默认 `all`，桌面端在该模式下会选择补充路由（见上文「回复模式前提」）。
- 没有真实双引擎并行执行、返工审核与人工验收；执行端是合成执行器，只验证协议、状态与租约，不验证模型质量。
- 矩阵 C07 因此仍是「局部」：计划、顺序分工、失败重试和停止已有，真实多引擎协作与验收标准未验。
