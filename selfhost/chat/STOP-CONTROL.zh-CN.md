# 停止一次运行

群里的「停止」不是删除消息，也不是撤销点名，而是让某个伙伴当前这一轮停下来。固定 v0.1.150 的桌面端和移动端都只发同一种请求：

```
POST /v1/conversations/{room}/executions/{work}/control?runEpoch={N}
{"operationId":"…","action":"stop"}
```

`runEpoch` 是调用方在列表里看到的那一轮运行编号。排队中的执行，下一轮编号是 `epoch + 1`；正在执行或已在停止中的，是当前 `epoch`。这个换算是客户端自己的函数 `botGroupStopRunEpoch` 算出来的，不是本服务另定的规则。

## 谁能停

只有伙伴的主人。群主、管理员这些角色不能停别人的伙伴，谁点的名也不影响这条规则；这和客户端自己的 `canStopBotGroupWork` / `isOwnBotGroupWork` 一致——群角色只决定谁在群里，不决定谁能控制别人账号里的伙伴。调用身份必须是本人，拿伙伴的 `X-Chat-Actor` 来停自己的任务也会被拒。

不属于自己的执行返回 `403 ROLE_REQUIRED`；不在这个群的执行编号返回 `404 EXECUTION_NOT_FOUND`。

## 停下来的三种结果

| 停止时的状态 | 结果 | 执行端看到什么 |
| --- | --- | --- |
| `queued` | 直接 `cancelled`，不会再被领取 | 领取为空 |
| `running` | 先变 `stopping`，等执行端收尾或租约到期 | 下一次心跳返回 `{"stopping": true}` 且不再续租；完成回写被 `409 EXECUTION_STOPPING` 拒绝，已停止的这一轮不会再把答案发进群 |
| 已经是 `stopping` 或已结束 | 幂等返回当前状态 | 无事发生 |

执行端按约定自己结束这一轮（`cancel` 或 `fail`）就立即变 `cancelled`；若执行端失联，租约到期（最多 90 秒）后由服务在下次读取或领取时结算为 `cancelled`，同一伙伴的下一条消息不会被这条永远挡住。`stopping` 的执行仍占着它所在话题的位次，不会让后一单插队；结算后下一单才能开始。

归档、解散、撤权与权限收回原本就会取消排队与在途执行，现在它们也会把 `stopping` 一并取消。

## 运行编号是一次比较并设置

`runEpoch` 不是日志字段，而是这次停止针对的那一轮运行的凭据。执行被别的执行端接管后 `epoch` 会加一；拿旧编号来停，会返回 `409 RUN_EPOCH_CONFLICT`，并在 `error.details.runEpoch` 里给出当前应使用的编号，新的一轮不受影响。调用方不传 `runEpoch` 时按当前状态停止——这是给更老的客户端留的路径，固定客户端在能读到编号时总是会传。

停止请求本身使用普通的 `operationId` 幂等：同一次点击重试只生效一次，同一编号换请求体会得到 `409 OPERATION_CONFLICT`。

## 原版客户端实测

固定 v0.1.150 未修改的移动端模块，用它自己的 `stop()` 走真实 HTTPS 与 SQLite，23 次实际请求：

1. 点名称呼伙伴后，执行记录是 `queued`、`epoch` 为 0。客户端调用 `stop()`，发出的路径正是 `/control?runEpoch=1`（0 + 1），服务端把这条执行变成 `cancelled`。
2. 再发一条并让执行端领取，记录变成 `running`、`epoch` 为 1。客户端再次 `stop()`，发出 `runEpoch=1`，服务端把状态变成 `stopping`。
3. 执行端心跳得到 `{"stopping": true}`；回写完成被 `409 EXECUTION_STOPPING` 拒绝；随后回写 `cancel`，状态变 `cancelled`。
4. 群里只有那两条点名消息，被停掉的两轮都没有留下答案。

复跑：仓库根执行 `python selfhost/tests/upstream_stop_control.py --upstream <v0.1.150 源码 checkout> --node <node> --esbuild <esbuild>`。[脚本](../tests/upstream_stop_control.py) · [场景](../tests/upstream_stop_control.mjs)

后端契约测试是 `test_work_control.py`（7 项），覆盖排队取消、在途停止与迟到答案拒绝、旧编号拒停与接管后编号、只有主人能停、租约到期结算、幂等与参数校验、私聊里同一条规则。

## 边界

- 这条路由只有 `stop`。v0.1.150 的聊天客户端里没有「暂停 / 恢复 / 插话」的执行动作：插话就是再发一条消息，暂停与恢复属于桌面端本地任务运行时，不是聊天服务协议。矩阵 S03「运行控制、插话、中止与恢复」验收的是本地任务运行时，本服务只完成它的群聊中止部分，S03 仍记为未验。
- 原版桌面端停止全部时先停计划（`POST /conversations/{id}/plans/{planId}`，`action: "stop"`）再停执行；计划接口已实现，停止全部会先关计划，见 [群计划](PLANS.zh-CN.md)。执行停止路径本身走的是同一条 `control` 路由。
- 「群里的 Cindy」（公共助手）在本服务里不存在，客户端里那条「取消等待助手电脑」的停止路径因此没有对应场景。
- 原生图形界面没有点过，真实模型没有跑；执行端是合成执行器，只验证协议与状态，不验证模型停止行为。
