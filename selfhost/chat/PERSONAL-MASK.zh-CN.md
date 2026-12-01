# 本人的 AI 替自己在群里回答

一个人把自己的一个伙伴绑到某个群。群里有人点名这个人时，这个伙伴替他回话：消息的作者是这个伙伴，并带上归属——谁、由谁的伙伴代答。伙伴不进群成员列表，向本人提问的人也拿不到任何额外权限。

设置只属于本人，群主不能替成员改。同一行的[群内授权](GROUP-ACCESS.zh-CN.md)（`bot-access`）管的是伙伴自己在群里能做什么；这里管的是伙伴**代表本人**时做什么，两者互不影响。本人在这个群里的名字与头像见[成员名片](MEMBER-CARD.zh-CN.md)。

## 协议

`GET /v1/conversations/{id}/mask` 返回当前状态；`POST` 带一个动作：

| 动作 | 请求 | 效果 |
| --- | --- | --- |
| `save` | `{operationId, type:"save", expectedRevision, settings}` | 写入设置，版本加一；`expectedRevision` 不等于当前版本则 `409 REVISION_CONFLICT`，不覆盖别人的新选择 |
| `resume` | `{operationId, type:"resume"}` | 恢复代答（定时档在本窗口内恢复） |
| `stop` / `participate` | `{operationId, type:"stop"}` | 暂停代答，并取消本人仍排队、在途的代答 |
| `digest` | `{operationId, type:"digest"}` | 本服务尚未实现私人汇总，明确返回 `400 UNSUPPORTED_CAPABILITY`，不假装已经发出 |

设置字段与固定客户端一致：`companionId`、`enabled`、`trigger`（`scheduled`/`manual`/`always`）、`start`、`end`（`HH:MM`）、`timeZone`（IANA 名称）、`resumeMinutes`、`collectTodos`、`digest`，以及可选的 `access`。`companionId` 必须是本人名下、未退役的伙伴，否则 `403 COMPANION_NOT_OWNED`。

状态 `status` 的取值：

| 状态 | 含义 |
| --- | --- |
| `unbound` | 还没绑定伙伴，或绑定的伙伴已退役 |
| `off` | `enabled` 为假，配置保留 |
| `paused` | 本人接管、手动停止，或本人刚才亲自发了言（仅定时与手动档） |
| `waiting` | 定时档在窗口外 |
| `enabled` | 现在会代答；手动档此时 `manualRunning` 为真 |

本服务不报告 `offline`：它没有各台电脑的在线状态，不拿猜测当托管状态。

## 什么时候回答

消息带点名时，服务对被点名的人逐个查他自己的设置：

- `always`：开启期间一直代答，本人输入、发送、在线都不自动接回，只有显式暂停或关闭才停。
- `scheduled`：只在每日窗口内代答；一次暂停只到下一个窗口开始为止。
- `manual`：`resume` 之后代答，`stop` 或本人亲自发言就停。

定时与手动档下，本人亲自发言即接回：同一事务里取消他排队中和在途的代答，之后新的点名不再排队。已取消的旧答复不补发。

代答执行以本人身份运行（`access_mode` 为 `owner`，`mask_owner_id` 是本人），产出消息的作者是伙伴，并带：

```json
"maskAttribution": {"self": {"id": "…", "name": "…", "avatarUrl": null},
                    "companion": {"id": "…", "name": "…", "avatarUrl": null}}
```

归属按消息固化，事后换绑伙伴不改变历史消息。伙伴不是群成员，所以它只能回写自己那一条代答执行，碰不到群里的其他内容；某条消息同时点名了本人和这个伙伴时，伙伴只以自己身份回一次，不会回两条。

## 提及收件箱

`GET /v1/conversations/{id}/mentions?scope=personal-unread|personal-history&limit=100&before=<seq>`，最新在前，返回 `{messages, hasMore}`。每条是被点名的那条消息；本人的伙伴已经代答过的，附带 `reply`（代答内容与归属）。

- `personal-unread` 只给本人还没确认的；`personal-history` 给全部。
- 广播 `@所有人` 不算点名本人。
- 已删除的消息不出现。

`POST /v1/conversations/{id}/mentions/read` 带 `{operationId, messageIds}`，只确认本人的这些提及，只能是本人确实被点名的消息，否则 `404 NOT_MENTIONED`。

确认提及与「读到哪」是两回事：它不动群里的普通已读位置；打开收件箱、展开代答、伙伴代答都不会替本人确认任何一条。

## 原版客户端实测

固定 v0.1.150 未修改的移动端模块，真实 HTTPS 与 SQLite，24 次实际请求：

1. 客户端读到 `/me` 的能力位，`mask()` 读出未绑定状态，`companions` 是本人的伙伴。
2. 绑定写在这个版本的客户端里被编译关闭（见下），因此按文档路由写入：读版本 1，写版本 2，状态 `enabled`。
3. 另一个账号点名本人；伙伴被领取的代答执行带 `mask_owner_id`、`mask_kind: reply`、`access_mode: owner`，来源就是那条问题。
4. 伙伴回写完成，消息作者是伙伴并带 `maskAttribution`；群成员列表里没有它。
5. 客户端用自己的 `maskMentions` 读到收件箱：问题原文、作者名，以及配对上的代答（伙伴名与回复原文）。
6. 客户端确认这一条后，未读为空，`personal-history` 仍能读到它。
7. 客户端用自己的发送路径亲自发言，状态变为 `paused`；再被点名时执行端领取为空。
8. 群历史里伙伴只有一条消息，归属指向本人。

复跑：`python selfhost/tests/upstream_mention_inbox.py --upstream <v0.1.150 源码 checkout> --node <node> --esbuild <esbuild>`。[脚本](../tests/upstream_mention_inbox.py) · [场景](../tests/upstream_mention_inbox.mjs) · [机器可读结果](../tests/personal-mask-20261201.json)

## 边界

- v0.1.150 里 `BOT_GROUP_PERSONAL_REPLIES_ENABLED` 是常量 `false`：桌面与手机的代答设置界面、发起代答与汇总的动作都是编译关闭的，`POST …/mask` 的动作在客户端会直接抛 `UNSUPPORTED_OPERATION`。因此上面的场景里，绑定与动作走文档路由，收件箱、状态读取和本人发言走原版客户端代码。这不是修改客户端，而是这个版本本身把界面收起来了；服务端按文档保存配置，供开启该能力的旧版客户端使用。
- 私人汇总（每日整理与手动汇总）未实现：请求被明确拒绝，`digestStatus` 保持 `idle`。
- 本服务没有设备在线状态，`status` 不会报告 `offline`；`homeDeviceId` 只报告已登记的归属电脑。
- 后端的单元与 HTTP 契约测试在 `test_personal_mask.py`（11 项），覆盖绑定与状态、代答执行与归属、伙伴不进成员、亲自发言接回、定时窗口、暂停取消、收件箱分页与已读、广播排除、归属边界、设置形状与版本冲突。
