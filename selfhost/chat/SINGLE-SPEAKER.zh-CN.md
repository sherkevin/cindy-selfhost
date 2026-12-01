# 单发言队列（`groupSingleSpeaker`）

本文记录 §4.0「服务器群：一次只有一位伙伴说话」在服务端的实现：谁回答、队列如何排队与自动推进、什么时候等「继续」，以及卡片进行中收到新消息如何处理。规则取自固定上游 v0.1.150（`49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815` 的 `docs/product-rules/bot-group-chat.md` §4.0，约 211–262 行）；wire 约定取自 `docs/dev-rules/protocol-compatibility/bot-group-single-speaker.md`。

## 原版规则（可执行部分）

- **能力位。** 服务端在 `/me.capabilities` 声明 `groupSingleSpeaker: 1` 后，§4.0 取代 §4.1–4.2 的回答者选择、同时想与自动续圈。
- **一次只有一位伙伴说话。** @ 一位伙伴只有它回答；@ 多位伙伴或已开启的 @所有伙伴按 @ 的先后排队。
- **没有 @ 人时按群设置。** `all`（默认）让所有能回答的伙伴按成员列表顺序排成一个队列；`mentioned` 不唤醒伙伴，也不新建或替换队列。
- **只有一位可答伙伴时不排队**，它直接回答。
- **前 5 位自动回答，第 6 位起每位等用户点「继续」。**
- **`NO_REPLY`。** 轮到的伙伴没什么可补充时回复 `NO_REPLY`，群里不显示，但这一步照样算说完。
- **队列停着等「继续」时**又发了符合回复条件的新消息，就是新问题：旧队列结束，按新消息另排。
- **卡片进行中**（讨论有伙伴正在答，或分工在做、停着等继续）时，发起人或管理员不 @ 人说的话仅在 `all` 时交给当前这一步：讨论里作为补充交给正在答的伙伴；@ 了人则按 @ 依次普通回复，`all` 且没 @ 人只由第一位伙伴回答，不另开队列。
- **话题里的消息不排队列**：点名多位依次回答，`all` 且没有接收人只由第一位伙伴回答，`mentioned` 且没有接收人保持安静。
- **群里的 Cindy 开着时**，`all` 下没有 @ 人的消息只由它回答，不排讨论队列。本服务不声明 `groupAssistantDevice`，不实现该分支。

## 开关与能力声明

`Store` 读取环境变量 `AINDY_SINGLE_SPEAKER`：

- 未设置或不是 `1`（默认）：保持 §4.1–4.2 的讨论轮次，`/me` 不声明该能力。
- `AINDY_SINGLE_SPEAKER=1`：`/me.capabilities.groupSingleSpeaker = 1`；所有人类群消息按 §4.0 派发，讨论轮次不再开启。

能力位是部署级开关，不是群设置：同一次部署内所有群行为一致。固定端桌面/手机据此把群标成 `singleSpeaker`，未启用独立回复时同时声明 `supportsDivision`（安排分工），并且单发言群里不再提供「继续讨论」（`chatServer.ts:1332`、`2729`、`3455`）。

## 存储

复用既有计划表，不新增表：

| 表 | 用法 |
| --- | --- |
| `group_plans` | 一条 `kind='talk'`、`status` 为 `running/waiting/done/stopped` 的队列卡；`current` 是当前步骤位置，`creator` 与 `organizer` 都是发起人 |
| `group_plan_steps` | 每位伙伴一步，`task` 为空（队列只说看法，不分派任务），`result` 是该步发布的消息 id，可为 `NULL`（`NO_REPLY`） |
| `group_plan_notes` | 卡片进行中发起人/管理员补充的话，`position` 指向当时正在回答的步骤，`during_turn` 标记该话是否在运行中到达 |

队列卡的 `fallback` 只列 `1. 伙伴名`，工作安排卡仍列 `1. 伙伴名: 任务`。

## 派发（`work_queue.start_talk`）

一条人类 depth 0 群消息写入后：

1. 取 `response_targets()`：显式点名优先；否则 `all` 群返回全部可答伙伴（成员顺序），`mentioned` 群返回空。再过滤作者本人、非伙伴、权限被收回、已移出的成员。
2. **话题消息**（`threadRootId` 非空）不建队列：点名了人就按点名顺序各排一条普通执行；没点名且 `all` 只排第一位；`mentioned` 且没点名不排。
3. 找房间里尚未结束的卡片（`open_card`）：
   - 讨论队列 `waiting`：先结束旧队列（`stopped`，撤销未完成步骤），再按新消息另排。
   - 讨论队列 `running`：
     - 没点名的发起人/管理员，且群为 `all`：这条话作为补充写入 `group_plan_notes`，不新排执行；
     - 其余可唤醒的消息：按点名顺序各排一条普通执行，或没点名时只排第一位；**不新建队列卡**。
   - 工作安排卡（`proposed/running/waiting`）：同样不新建队列卡；可唤醒的消息按上面的规则排普通执行。
4. 没有卡片、主群：
   - 只有一位可答伙伴：直接排一条普通执行，不建卡。
   - 多位：新建 `talk` 队列卡，把步骤 0 排为执行并广播 `plan.changed`。

`mentioned` 群的无 @ 消息在第 1 步后 `targets` 为空，直接返回：既不排执行，也不动正在等待的队列。

## 自动推进（`plans.after_turn`）

步骤执行以 `complete` 结算时：

1. 该步标记 `done`，`result` 记录发布的消息 id；`NO_REPLY`（没有发布消息）记为 `NULL`，客户端据此显示「跳过」。
2. 有下一步且位置 `< 5`：立即排下一步，计划保持 `running`。
3. 有下一步且位置 `>= 5`：计划转 `waiting`，等用户点「继续」。
4. 没有下一步：计划转 `done`。

`action: continue` 要求计划 `waiting`、当前步 `done`、下一步 `pending`，然后排下一步并回到 `running`。`action: stop` 只允许发起人，结束整条队列并停止当前执行；迟到的 `complete` 返回 `409 EXECUTION_STOPPING`。`fail/cancel` 把该步标记 `failed` 并让计划转 `waiting`，由「重试」重做该步。

## 接口

| 请求 | 用途 |
| --- | --- |
| `GET /v1/me` | 开启开关后返回 `capabilities.groupSingleSpeaker: 1` |
| `GET /v1/conversations/{room}/plans` | 队列卡；`kind` 为 `talk`，`steps[]` 含显式 `resultMessageId`（可为 `null`） |
| `POST /v1/conversations/{room}/plans/{id}` | `{operationId, expectedRevision, action}`；`action` 为 `continue/stop/retry/...` |
| `POST /v1/conversations/{room}/plans/{id}/messages` | 卡片进行中的补充话；讨论队列只在 `running` 时接受，`waiting` 返回 `409 PLAN_CLOSED` |
| `POST /v1/conversations/{room}/messages/{id}/continue` | 释放暂存请求时按 §4.0 建队列；非暂存消息上的旧客户端「继续讨论」只给点名伙伴或第一位伙伴再排一条普通执行 |

## 测试

`test_single_speaker.py`（16 项，`AINDY_SINGLE_SPEAKER=1` 的进程内 HTTP 夹具）：

- 点名 3 位：建一张 `talk` 卡、按点名顺序 3 步、自动接续至 `done`，每条回答都是独立消息；
- 点名 6 位：前 5 位自动，第 6 位停在 `waiting`；`continue` 后运行并完成；
- 单一伙伴：直接回答，不建卡；
- `mentioned` 群无 @：不建卡、不排执行；
- 等待中的队列遇到 2 位新请求：旧队列 `stopped`，按新消息另排；
- 等待中的队列遇到 1 位点名：旧队列同样结束，新消息只排一条普通执行；
- 话题点名 2 位：不建卡，按点名顺序排 2 条；话题无点名：只排第一位；
- 队列运行中 @ 另一位：不新建卡，只给被 @ 的伙伴排普通执行；
- 队列运行中发起人无 @ 补充：写入 `note_message_ids`，不排执行，队列继续推进；
- 暂存请求经 `continue` 释放：按 §4.0 建队列卡，而不是开启讨论轮次；
- 新问题取消更早的暂存请求：暂存行标为已释放，队列只排新消息，旧请求不会在两分钟兜底时另答；
- 旧客户端对普通消息发「继续讨论」：只给点名伙伴或第一位伙伴再排一条普通执行，不建卡；
- `/me` 在开关打开时声明 `groupSingleSpeaker: 1`；
- 停止：计划 `stopped`，当前执行转 `stopping`，迟到完成 `409`；
- 停止归属：群主不是发起人时不能停；发起人也不能借卡片停别人名下的伙伴（`403`），队列继续运行；
- `NO_REPLY`：没有发布消息的 `complete` 让该步 `done` 且 `resultMessageId` 显式为 `null`，队列继续下一步。

运行方式（在 `selfhost/chat` 下）：

```bash
TMPDIR=/media/data3/dengkw/projects/cindy-selfhost-work/verify/tmp \
  /media/data3/dengkw/projects/cindy-selfhost-work/verify/venv/bin/python -m unittest test_single_speaker -v
```

## 与原版的差距

- **补充话不能打断已在进行的模型调用。** 服务端把补充记入队列卡（`note_message_ids`），但领取执行的返回里没有补充内容，固定端运行中的模型调用收不到实时插入；是否在下一轮自行读取由客户端执行器决定。
- **「跳过」已实现（2026-12-02）。** talk 卡片声明 `supportsPendingSkip`；可跳过未来 `pending` 步骤，或跳过仍为 `queued` 的当前步（须提交匹配的 `executionId`）。服务端只认该步骤伙伴的主人，已领取的执行不能用 skip 停止。见 [讨论队列跳过](OWNED-QUEUE-SKIP.zh-CN.md)。
- **卡片停止没有「只停自己的那几步」。** 单条执行停止按伙伴主人判断（`executions/{id}/control` 只允许主人），卡片级停止要求发起人且每个未完成步骤的伙伴都属于本人，否则 `403`；§4.0 的「只停自己的几步、其余继续」尚未实现，群主/管理员不获得额外停止权。
- **群里的 Cindy 分支未实现。** 不声明 `groupAssistantDevice`，`all` 群无 @ 消息始终排伙伴队列。
- **工作安排卡的 §7.4 补充/返工**沿用原有 `plans/{id}/messages` 实现，本文只覆盖讨论队列路径。
- **固定端 UI 未在真实屏幕上驱动。** 已用固定 v0.1.150 未修改移动客户端的数据层与投影在真实回环 HTTPS/SQLite 上验收 80 次请求 PASS：`groupSingleSpeaker` 能力位、无 @ 全群消息建一张 6 人队列卡且只有队首执行、前 5 步自动推进、第 6 步 `waiting` 由发起人 `continue` 释放、`NO_REPLY` 记 `skipped`、普通成员无管理入口、等待中遇到新问题旧队列先停止再另排；真实图形界面与物理设备操作仍需复验。[机器可读结果](../tests/single-speaker-native-20261202.json)
