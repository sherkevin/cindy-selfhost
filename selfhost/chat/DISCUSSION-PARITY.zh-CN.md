# 群讨论与分工的协议补全

固定 v0.1.150 桌面端只在服务端 `/me` 声明 `capabilities.groupDiscussionParity: 1` 时，才使用下面三组行为（`chatServer.ts:1315`、`1330`）：

1. 群消息正文可带 `mentionsAll` 与 `planningMode`（`5236`）：`mentionsAll` 表示这条消息同时点名了全体伙伴；`planningMode` 为 `explicit`（用户主动「安排分工」或修改待开始安排）或 `auto`（宿主判断是否分工）。
2. 宿主判断「不用分工」后，用 `POST /messages/{id}/continue` 带 `automatic: true` 放开请求（`2908`、`2913`）。
3. 停止判断、被新消息顶替或明确分工失败时，用 `POST /messages/{id}/cancel-planning` 取消挂起（`656-661`、`5265`、`5270`）；明确分工失败带 `failed: true`（`2930`），客户端随后提示重试，而不是静默降为普通讨论。

本服务此前不声明该能力，桌面端的 `cancelPlanning` 直接返回，挂起只能等两分钟兜底；这就是「安排中途停止/替换会留下挂起」的根因。声明能力后，本服务同时实现三项，缺一不可：只做取消接口而不接收两个消息字段，普通发言会因 `UNSUPPORTED_CAPABILITY` 发不出去；不接收 `automatic`，判断后的释放会失败。

## 取消一个挂起

```
POST /v1/conversations/{id}/messages/{messageId}/cancel-planning
{"operationId":"cancel-plan:<messageId>:<failed>","failed":false}
```

- 只有 `deferExecution` 挂起的请求可以取消；消息保留在时间线里，内容不变。
- 取消后这条请求不会再建计划、不会唤醒任何伙伴，也不会在两分钟后被兜底释放成普通回答。
- 如果两分钟兜底已经排入普通执行、但还没被领取，取消会把它置为 `cancelled`；已经开始的回合不在这里停，由执行控制负责（桌面端停止回合时会另发执行停止）。
- 计划已经拥有这条请求时（`group_plans.source` 命中），取消不碰计划内的执行；停计划走计划自己的 `stop`。
- 已被放开（继续或取消）的请求不能再建计划，返回 `409 PLAN_CLOSED`：取消要栅栏化迟到的安排结果，避免它在取消之后又复活。
- 只有消息作者，或本群群主/管理员可以取消；其他人返回 `403 ROLE_REQUIRED`。
- 取消是幂等的：对已取消、已被兜底释放、或从未挂起的消息再次调用都返回成功。桌面端在失败后按退避重试同一条取消，直到拿到成功回执，所以这里不能返回 `NOT_DEFERRED` 之类的错误，否则会无限重试。
- `failed` 必须是布尔值，本服务只把它当作协议字段接收；失败提示由桌面端展示。

## 发送字段与自动释放

- `mentionsAll`：布尔值，只对群有效。为 `true` 时出现在消息视图里，其他读者可据此保留「@全体伙伴」的原意；`mentions` 列表仍是分发依据。
- `planningMode`：只接受 `explicit` 或 `auto`；本服务没有带模型的规划器，因此校验后不保存，也不改变行为。
- `automatic`：`continue` 的可选布尔值。释放规则与普通 `continue` 完全一致：只释放一次，计划已拥有请求时不产生额外执行。
- 两个发送字段在直聊里没有意义，返回 `400 UNSUPPORTED_CAPABILITY`；非法取值返回 `400 INVALID_PARAMS`。

## 边界

- 桌面端本身没有驱动；本服务不运行辅助规划器，`planningMode` 只是被接受和校验，桌面端如何判断是否分工不在服务端。
- 回复模式已支持 `all` 与 `mentioned`（新群默认 `all`，见 [回复模式](RESPONSE-MODES.zh-CN.md)）：`all` 群里无点名消息会唤醒全体伙伴，桌面端也会把计划进行中的补充话发到计划路由。自动分工仍取决于桌面端自己的规划器，本服务不运行规划器。
- 兜底仍保留：桌面崩溃、退出或始终不发取消时，两分钟后请求按普通消息释放，消息不会被永久搁置；这与「用户主动停止/替换立即取消」不冲突。
- 执行端仍是合成执行器，不验证模型质量、真实双引擎并行与人工验收；矩阵 C07 维持「局部」。

## 验证

专项 `test_discussion_parity.py` 6 项，覆盖：`/me` 能力位；两个发送字段的接收、回显与非法值；直聊拒绝；取消后 `continue` 与两分钟兜底都不产生执行且消息仍在；取消幂等与作者/管理员权限；兜底已排队执行的撤回、计划执行不受影响；放开后迟到建卡返回 `409 PLAN_CLOSED`；`automatic` 只释放一次。完整后端 **24 模块 / 152 项全部通过，0 失败、0 跳过**（561.995 秒）。固定桌面端契约由上述源码行给出，桌面进程与真实规划器未运行。

复跑：安装 `requirements.txt` 与 `requirements-invitations.txt`，在 `selfhost/chat` 执行 `python -m unittest -v test_discussion_parity`；完整后端回归的命令见 [验证记录](../docs/VERIFICATION.zh-CN.md)。
