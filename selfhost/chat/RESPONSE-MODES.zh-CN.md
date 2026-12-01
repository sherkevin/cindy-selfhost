# 回复模式与无点名消息

群设置里的「没有 @ 人的时候」有两个值：`all`（「大家都可以接话」，产品默认）和 `mentioned`（「只有被 @ 的回答」）。固定 v0.1.150 桌面端从房间读取这个值（`chatServer.ts:2729` 的 `replyMode: s.room.response_mode`），并用它决定一条消息是否叫醒伙伴：

- 发送时 `canTrigger = !direct && (分工 || @所有伙伴 || 点名了伙伴 || (没有点名 && response_mode !== 'mentioned'))`（`chatServer.ts:5201`）。
- 只有 `canTrigger` 为真时，计划进行中的无点名补充话才会发到 `POST /plans/{id}/messages`（`5202-5204`）；`mentioned` 群里它按普通消息处理，保持安静。这是此前「计划补充话在桌面端不可达」的原因。
- 计划判断（`deferExecution`）也以 `canTrigger` 为前提（`5208`）。

本服务此前只提供 `mentioned`，因此上面两条在真实桌面操作里都不会发生。

> 本文描述**默认部署**（`/me` 未声明 `groupSingleSpeaker`）的行为。以 `AINDY_SINGLE_SPEAKER=1` 启动后，§4.0 单发言队列取代 §4.1–4.2 的派发：主群多位伙伴排成一张 `talk` 队列卡、前 5 位自动、第 6 位起等「继续」、话题不排队列。见 [单发言队列](SINGLE-SPEAKER.zh-CN.md)。

## 服务端规则

- **显式点名永远优先**：`mentions` 非空时，只唤醒这些成员，与回复模式无关。
- **`all`**：人类发送、没有点名任何成员的消息开启一轮讨论（§4.2）：首圈所有伙伴并行各排一条执行，结圈后第二圈起按加入顺序依次轮换，最多 3 圈、10 条伙伴消息，整圈无人发言即结束。附件、群简介、历史等与点名消息完全一致。只有 `mentionsAll` 标记而 `mentions` 为空时同样按全体处理；两者同时存在时以 `mentions` 列表为派发依据（桌面端会把 @所有伙伴展开进列表）。圈次与额度规则见 [讨论轮次](DISCUSSION-ROUNDS.zh-CN.md)。
- **`mentioned`**：无点名的消息保持安静，不排执行、不建队列。
- **话题不改变全员派发**：默认部署没有声明 `groupSingleSpeaker`，按 §4.1 处理——`all` 群里一条无点名的话题回复同样唤醒全部伙伴，只是每条执行带同一个 `threadRootId`；在话题里点名仍只叫被点名的人。开启单发言队列后改按 §4.0：话题不建队列，无点名时只叫第一位伙伴。
- **伙伴自己的回复不扇出**：`all` 群里伙伴无点名发出的回答不会再次唤醒全体成员，否则每条回答都会开启新一轮；轮次内伙伴的回答由圈次调度接手（同一圈内已排期的伙伴不会因被点名而多答一次），伙伴点名圈外的伙伴仍按 `groupTeammateMentions` 的规则交接。这条限制同时覆盖 `mentionsAll` 标记——它表示人类选择了「@所有伙伴」，不用于伙伴回复。
- **放开暂存时同样按模式派发**：`continue` 或两分钟兜底把一条暂存请求按普通消息释放时，`all` 群唤醒所有伙伴，`mentioned` 群保持安静。
- **计划补充不重复派发**：`POST /plans/{id}/messages` 的补充话只归属当前步骤，不参与 `all` 的全体派发。

## 设置存储

`PATCH /v1/conversations/{id}` 现在接受 `responseMode`（`all` 或 `mentioned`），与 `expectedRevision`、`operationId` 一起提交；非法值返回 `400 INVALID_PARAMS`。设置写入 `room_settings`，随 `conversation.updated` 事件同步给两端。

- 新建群默认 `all`，与产品默认一致；旧数据库升级时同一列按 `all` 补齐，旧群因此获得产品原本就有的默认行为。
- 直聊房间固定返回 `mentioned`，并拒绝修改（`FIXED_DIRECT_ROOM`）：一个直聊只有一位伙伴，没有「要不要接话」的问题。
- `speakingMode` 仍只接受 `auto`。`sequential`（「始终轮流」）的排队语义本服务没有实现，显式请求返回 `400 UNSUPPORTED_CAPABILITY`，不会被存成一个看似生效的设置。

## 与原版的差距

- 轮次编排已实现：一轮最多 3 圈、10 条伙伴消息，第二圈起能看到前面的回答，`continue` 路由按原名单原顺序重开一轮。剩余差距在界面与服务端群里没有 `round-end` 分隔线（固定 v0.1.150 客户端只在本地群产生它，服务端群把它映射成普通通知），因此看不到「伙伴们说完了 · 继续讨论」按钮；服务端仍接受该路由，桌面端 `continueRound` 与无分工时的自动 `continue` 都可调用。
- 默认部署没有服务端讨论队列卡（`talk` 计划）；`all` 的派发是逐条执行，不是一张按顺序推进的队列卡。开启 `AINDY_SINGLE_SPEAKER=1` 后队列卡生效，但本文的讨论轮次规则不再适用。
- 10 条额度只计轮次调度的回复；伙伴回复里手交点名、走普通交接的任务不占轮次额度，也不受圈数约束。
- 手交点名若指向本轮名单内的伙伴，不会额外入队（他本轮已有一次机会）；如果该轮随后结束，被点名者不会因为这次点名单独回答。
- 没有「群里的 Cindy」：§4.0 的单发言群里，它开着时 `all` 下的无点名消息由它回答；本服务没有这项能力位，按上面的全体派发处理。
- 默认部署没有声明 `groupSingleSpeaker`，因此也没有 §4.0 的单发言队列；依次发言、前 5 位自动回答、第 6 位起等「继续」只在 `AINDY_SINGLE_SPEAKER=1` 的部署里生效。
- 没有带模型的规划器；`deferExecution`、`continue` 与计划判断仍由桌面端自己决定。
- `@所有伙伴` 的两个广播开关（`groupMentionAudiences`、`groupMemberMentionAll`）未实现，因此界面不会出现这两个入口；手写请求带 `mentionsAll` 时按已开启处理。

## 验证

专项 `test_response_modes.py` 10 项，覆盖：新群默认 `all` 且唤醒全部伙伴；`mentioned` 保持安静；只有 `mentionsAll` 标记、没有展开点名时仍到达全体；无点名话题回复同样到达全体，话题内点名只叫目标；两种模式下显式点名只叫目标；伙伴无点名回复不扇出、点名回复照常交接；暂存放开按模式派发；计划补充不重复派发；取值校验、`sequential` 拒绝与直聊禁止修改；旧库升级补齐两列。

复跑：

```sh
cd selfhost/chat
python -m unittest -v test_response_modes
```

固定桌面端源码契约见上文行号；桌面进程本身未运行。轮次与 `continue` 的专项见 [讨论轮次](DISCUSSION-ROUNDS.zh-CN.md) 的 `test_discussion_rounds.py` 21 项。
