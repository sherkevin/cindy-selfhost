# 讨论轮次（多轮讨论）

本文记录 §4.2「一轮讨论」在服务端的实现：一条人类消息如何开启一轮、伙伴如何分圈回答、什么时候结束，以及「继续讨论」如何重开一轮。规则取自固定上游 v0.1.150（`49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815`）的本地群实现，协议取自同一版本的桌面端服务端群路径。

## 原版规则（可执行部分）

- **一轮由一条人类群消息开启。** 伙伴自己的回答不会开启新一轮，只按点名交接（`botGroupChatService.ts:2200-2210` 附近的 `startRound` 调用点）。
- **每人每圈最多一条。** 一圈里每位伙伴只有一次发言机会。
- **最多 3 圈、10 条伙伴消息。** `MAX_CIRCLES_PER_ROUND = 3`、`MAX_BOT_MESSAGES_PER_ROUND = 10`（`botGroupChatService.ts:74-75`）；消息额度在每圈开始时和每次发言前都会检查（`1260-1271`）。
- **首圈：** 无点名的广播消息由所有回答者并行回答，互不等待（`1264-1267`，`parallelFirstCircle` 由 `isParallelBroadcast` 决定，`2207`）；点名消息按点名顺序逐位回答。
- **第二圈起轮流。** 每圈起点后移一位：`rotateResponders(responders, circle)`（`540-544`）；同圈内后发言的伙伴能读到前面的回答。
- **整圈无人发言即结束。** `if (!spokeThisCircle) break`（`1275`）。
- **单伙伴只有一圈。** `responders.length > 1 ? 3 : 1`（`1260`）。
- **继续讨论：** 沿用上一轮的回答者与顺序，一律轮流（`parallelFirstCircle: false`），额度重置（`2267-2286`）。
- **轮末分隔：** 本地群在有人发言后追加 `round-end` 消息（`1279-1285`），界面据此显示「伙伴们说完了 · 继续讨论」。
- **新消息取代旧轮：** 新的人类消息写入后先 `cancelRound(groupId, scope)` 再处理回答，源码注释写明「A new user message supersedes whatever the group was saying or deciding」（`botGroupChatService.ts:2193-2195`）；旧问题的排队回答不继续。

服务端群（本服务对接的形态）由桌面端计算 `round.canContinue`（`chatServer.ts:2774`）：当前没有排队/运行中的执行，且存在普通执行或一条人类讨论消息。点击继续时 `continueRound` 找到源消息并 `POST /conversations/{id}/messages/{sourceId}/continue`（`5553-5559`）。注意固定版本里 `continueDiscussion` 只出现在完成回执中（`chatServer.ts:3455`），客户端不再消费它；服务端群的 `messageView()` 把 `origin: 'system'` 的消息一律映射成 `notice`（`1905-1911`），因此服务端群界面不会渲染 `round-end` 分隔线，也就没有那个按钮。协议路由仍然存在，桌面端按钮之外的 `continueRound` 与无分工时的自动 `continue` 都会调用它。

## 服务端的实现

### 存储

新表 `discussion_rounds`：

| 列 | 含义 |
| --- | --- |
| `id` | 轮次 ID |
| `room` / `source` / `requester` | 群、开启这一轮的消息、发起人 |
| `lane` | 话题根（没有话题时为空） |
| `responders` | 这一轮的回答者，JSON 数组，顺序即点名顺序或成员加入顺序 |
| `cursor` / `circle` | 当前圈内的下一位、当前圈号（从 0 起） |
| `posted` / `spoke` | 本轮已发布的伙伴消息数、当前圈是否有人发言 |
| `dropped` | 本轮中执行失败、不再排期的伙伴，JSON 数组 |
| `sequential` | 首圈是否逐位回答（点名或只有一位伙伴时为 1） |
| `state` | `active` 或 `ended` |

`group_work` 增加 `round`、`circle` 两列，唯一键改为 `(bot, source, plan, plan_step, round, circle)`：同一伙伴可以在同一轮的下一圈再次获得一次机会，旧的四列键会把这次机会当作重复而丢弃。旧库在打开时按六列重建一次，已有行补齐 `round=''`、`circle=0`。`discussion_rounds` 缺 `dropped` 列时原地补齐。

### 开启一轮

`Store.post()` 在写入一条 depth 0 的人类群消息后调用 `work.start_discussion()`：

1. 用回复模式得到候选回答者（`all` 为全体成员，`mentioned` 为无，点名永远优先），再过滤掉不可用者：作者本人、非伙伴、`access=none`、已解散/归档、已不是成员。
2. `sequential = 点名非空 or 回答者只有一位`。
3. 写入 `discussion_rounds`，然后首圈：顺序模式只排第一位，广播模式全员各排一条。
4. 每条排期写入 `group_work`（带 `round`/`circle`）与 `work_chain`，并广播 `execution.changed`。

被暂存的请求（`deferExecution`）不在这里开启：它等 `continue` 释放或两分钟兜底，两条路径都改走 `start_discussion()`，因此被释放的请求同样按轮次回答。

同一房间出现新的人类 depth 0 消息时，`Store.post()` 在开启新一轮之前先调用 `end_rounds()` 取代进行中的讨论（§4.2「新的人类消息取代群正在说的话」）：旧轮排队中的排期直接取消，运行中的执行标记为 `stopping`，由执行器在下一次心跳得到停止指令后取消；旧轮之后到达的 `complete` 返回 `409 EXECUTION_STOPPING`，不会把旧问题的回答发出来。更早仍未释放的暂存请求也一并标记为已释放，两分钟兜底不会再回答这个被取代的问题（原版在同一处也调用 `cancelPlanning`）。直聊、计划补充话（`quiet`）与历史导入不触发取代。

### 推进

每条排期的执行结算时（完成、无回复、失败、取消），`finish()` 调用 `_settle_round()`：

1. 先累计额度：只有真正发布了消息的结算才让 `posted` 加一。
2. `posted >= 10` → 结束本轮。额度在结算时生效；首圈同时排好的回复如果晚于第 10 条到达，内容被丢弃、不发布，执行照常结算——与 §4.2「晚到的回复在额度用完后丢弃」一致。
3. 当前圈还有下一位 → 顺序模式立即排下一位；广播模式的首圈不补位（首圈是同时排好的）。
4. 当前圈结束：整圈无人发言、只有一位伙伴、或已是第三圈 → 结束本轮；否则进入下一圈，`circle` 加一、`cursor` 归零、`spoke` 清零。
5. 下一位按 `rotateResponders` 的轮换顺序取；不可用或本轮已失败的伙伴跳过。
6. 新排期写入的 `context_seq` 是房间当前序号，因此后发言的伙伴读得到前面已经发出来的回答。首圈并行排期则统一用开启消息的序号。

失败（`fail`）把该伙伴记入 `dropped`，本轮后续圈不再请它；取消分两种：有人主动停止（`stop`、停止后执行器的 `cancel`、租约到期的 `stopping`）结束整轮；取消安排（`cancel-planning`）撤销尚未开始的排期，若这些排期属于一个轮次，该轮随之结束。成员被移出、权限被收回一类的取消只是取消那一条执行，轮次继续并跳过该成员。归档/解散群时先结束所有活动轮次。

结束一轮时，同轮其他排队中的发言一并撤销，运行中的标为 `stopping`；否则并行首圈里被停止一支后，其余伙伴仍会把旧问题的回答发出来。被结束轮次的任何迟到完成都因 `_round_has_room` 的 `state` 检查而不发布。

### 继续讨论

`POST /v1/conversations/{id}/messages/{messageId}/continue` 的行为：

- 该消息仍是被暂存的请求 → 释放它并开启一轮（原有语义）。
- 该消息不是暂存请求，或早已释放且开过轮次 → 「继续讨论」：取该消息最近一轮的回答者，过滤后按原顺序开新的一轮，`sequential=1`，只排第一位；额度、圈数全部重置。
- 只有真人能续轮（§4.2「用户点『继续讨论』才开启新一轮，伙伴不能自己续轮」）：发起者必须是人类账号，源消息必须由人类发出，伙伴自己的消息不是讨论源；`automatic: true` 的自动释放只是对已完成的旧请求的迟到重试，不会开启新轮。
- 最近一轮仍在进行，或同房间另一轮仍在进行 → 什么都不做，重复点击或重试不会叠加，一个房间同时只讨论一个问题。
- 没有任何可用回答者 → `409 MEMBER_UNAVAILABLE`；非成员 → `403 ROLE_REQUIRED`；伙伴发起 `403`，伙伴消息作源 `400`。
- 被计划消费的请求（已释放但没有开过轮次）保持安静：继续按钮不会给一个已经交给计划的消息再开一轮讨论。

## 与原版的差距

- 服务端群界面没有 `round-end` 分隔线，也就看不到「伙伴们说完了 · 继续讨论」按钮。这是固定客户端的行为（`messageView()` 把 system 消息映射成 `notice`），服务端无法通过协议补齐；按钮之外的 `continueRound`、无分工时的自动 `continue` 都可用。
- 没有服务端讨论队列卡（`talk` 计划）。
- 10 条额度只计轮次调度的回复；伙伴回复里手交点名、走普通交接的任务不占额度，也不受圈数约束。
- 手交点名指向本轮名单内的伙伴不会额外排期（他本轮已有机会）；若该轮随后结束，被点名者不会因这次点名单独回答。
- 失败伙伴按「本轮不再排期」处理，与原版 `dropped` 一致；但原版按成员实时状态（暂停等）跳过，本服务的暂停状态以 `access` 与成员关系表达，两者等价的部分已覆盖。

## 验证

专项 `test_discussion_rounds.py` 21 项：

1. 广播首圈并行，随后两圈轮流，起点后移，共 6 条，`context_seq` 递增，不带 `plan_id`。
2. 整圈无人发言时本轮结束（4 条）。
3. 单伙伴只有一圈。
4. 点名顺序被遵守且从不并行；下一圈从点名顺序的下一位开始。
5. 4 位伙伴时恰好停在 10 条。
6. 11 位伙伴时首圈排 11 条，第 11 条回复晚于额度到达被丢弃，实际只发布 10 条。
7. 轮内点名已排期伙伴不产生第二条执行。
8. 停止排队中的发言结束整轮，不把机会交给下一位。
9. 停止运行中的发言，执行器取消结算后整轮结束。
10. 失败的伙伴不再出现在后续圈次。
11. 已释放的暂存请求结束一轮后，再次「继续讨论」按原名单原顺序开新轮。
12. 「继续讨论」沿用上一轮回答者与顺序，重复请求不叠加。
13. 只有真人能续轮：`automatic` 迟到释放不再开轮，伙伴发起 `403`，伙伴消息作源 `400`。
14. 没有可用回答者时 `409`，非成员 `403`。
15. 新的人类消息取代进行中的轮次：旧轮排队中的执行全部取消，新消息按自身顺序另开一轮。
16. 被取代轮次里正在执行的发言被标记停止；它迟到的完成请求返回 `409`，不会发出旧问题的回答，新消息照常排队。
17. 停止并行首圈中的一条排队发言，同轮其他排队发言一并撤销（3 条全部 `cancelled`）。
18. `@所有伙伴` 展开成点名列表时首圈仍并行，两位伙伴的 `context_seq` 都等于开启消息。
19. 已释放请求的 `cancel-planning` 会停止其运行中的发言（标记 `stopping`，迟到完成 `409`）。
20. 被新消息取代的暂存请求，其两分钟兜底不再回答；执行只属于新消息。
21. 同房间另一轮进行中时，「继续讨论」不会叠加第二轮。

```sh
cd selfhost/chat
python -m unittest -v test_discussion_rounds
```

原版协议验收用固定 v0.1.150 的未修改移动客户端代码构建 bundle，在真实回环 HTTPS 与 SQLite 上以两个账号、两位合成伙伴执行：移动端 `send`/`load` 与 `chatGroupView` 验证首圈上下文、跨账号 running/idle 投影、圈次轮换和 3 圈上限；「继续讨论」按固定桌面 `continueRound` 的原始 HTTP 形状调用，验证同名单同顺序、额度重置、重复操作不叠加、自动释放不开新轮、伙伴发起被拒，共 66 次请求 PASS；单独负向探针确认伙伴不能续轮，38 次请求 PASS。两组合计 104 次真实请求（审阅修复后在最终代码上复跑，结果不变）。桌面进程与图形界面未运行，桌面仅以源码契约与 HTTP 形状参与。

```sh
python selfhost/tests/upstream_discussion_rounds.py --upstream <v0.1.150 源码> --esbuild <esbuild>
AINDY_ROUND_PROBE=1 python selfhost/tests/upstream_discussion_rounds.py ...
```

本轮另外复跑了受影响的 9 个模块（`test_work_queue`、`test_work_control`、`test_plans`、`test_response_modes`、`test_discussion_parity`、`test_milestones`、`test_personal_mask`、`test_runner_api`、`test_topic_follow`）共 73 项，301.964 秒，全部通过。
