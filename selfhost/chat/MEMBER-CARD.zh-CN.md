# 成员名片：一个人在一个群里的名字与头像

群里的名字和头像属于「这个人 + 这个群」，不属于账号。改群昵称不会改账号名，换群头像不会换账号头像，也不影响其他群。设置只属于本人：群主和管理员都不能替别人改。

这条也是 C10 的最后一块，前两块见[个人代答](PERSONAL-MASK.zh-CN.md)与[伙伴在群里能做什么](GROUP-ACCESS.zh-CN.md)。

## 协议

固定客户端把两件事写在同一个路由上，按字段区分：

| 请求 | 效果 |
| --- | --- |
| `POST /v1/conversations/{id}/nickname` `{operationId, actorId, nickname}` | 写入本人的群昵称；`null` 或全空白等于恢复账号名，最多 40 字，前后空白会被去掉 |
| 同一路由 `{operationId, actorId, avatar}` | 写入本人的群头像；`null` 等于恢复账号头像 |
| 同一路由同时带两个字段 | 两个都写；没带的字段保持不变 |

授权：

- 只能写本人，或本人名下伙伴的名片（伙伴主人代它写）；写别人的名片返回 `403 ACTOR_NOT_OWNED`，非群成员访问返回 `403 NOT_MEMBER`。
- 只能写给本群已加入的成员；伙伴没加入这个群就没有它的名片。
- 私聊不参与：昵称与头像路由在私聊里返回 `403 FIXED_DIRECT_ROOM`，私聊继续用账号名。
- 已归档或已解散的群拒绝写入（`409 CONVERSATION_ARCHIVED` / `409 CONVERSATION_DISSOLVED`）。

头像沿用本服务既有的显示图策略（`profiles.accepts_avatar`）：内置预设 `cindy://avatar/preset/{cindy,dash,lizi}`，或管理员在 `OPEN_CINDY_AVATAR_ORIGIN` 指定来源下的图片地址；其他地址返回 `400 UNSUPPORTED_AVATAR`。客户端选图后先上传到账号的公共资源服务，再把得到的公开地址写进群里——上传属于账号服务，不在聊天服务内。

## 成员列表看到什么

成员列表与快照对每个人返回：

| 字段 | 内容 |
| --- | --- |
| `name` | 本群昵称；没设置时是账号名。客户端用它显示名字、@ 候选与消息作者 |
| `displayName` | 始终是账号名，给「本群昵称」输入框做占位 |
| `nickname` | 本群昵称，没设置为 `null` |
| `avatar` | 账号头像 |
| `groupAvatar` | 本群头像，没设置为 `null`，客户端优先显示它 |
| `defaultAvatarUrl` | 本服务不下发组织默认头像，固定为 `null` |

不返回 `orgName`、`department`、`departmentPath`、`external`：固定客户端规定个人视角不下发任何部门字段、`external` 恒为假、不出现外部标识。本服务是个人自托管部署，按这一侧实现，不伪造企业字段。

## 名字变了吗，历史会不会跟着变

消息保存的是发送当时的账号名；显示时由客户端按当前成员列表解析作者名。因此：

- 改群昵称后，群里所有人看到这个人的旧消息与新消息都显示新名字，但服务端保存的消息体没有被改写。
- 一起写进消息的归属字段（例如代答的 `maskAttribution`）不因改名而变化。
- 人离开群后不再是成员，他的旧消息回退显示保存时的账号名，并按「不在群中」标注。

成员资料变化会发出 `membership.changed`，群内订阅者和其他设备据此刷新名单。

## 与原版客户端实测

固定 v0.1.150 未修改的移动端客户端，真实 HTTPS 与 SQLite，17 次实际请求：

1. 客户端读到 `/me` 的 `groupMemberAvatar: 1`。
2. 客户端用 `chatGroupView` 渲染成员页：本人显示账号名，头像为账号头像。
3. 客户端自己的 `manageGroup({type:'nickname'})` 写群昵称（前后空白被去掉），再次读取渲染为群昵称，`displayName` 仍是账号名。
4. 改名前的消息：服务端保存的作者名仍是账号名，页面按当前成员解析成群昵称；改名后新发的消息同样显示群昵称。
5. 群头像写入后，成员页的 `groupAvatar` 与显示头像都换成群头像，账号头像不受影响；只在这个群生效。
6. 客户端自己的 `manageGroup({type:'avatar', avatar:null})` 恢复账号头像，群昵称保留。
7. 另一个账号试图改这个人的名片返回 `403 ACTOR_NOT_OWNED`；本人把昵称清空后回到账号名，`/me` 始终是账号名。

复跑：`python selfhost/tests/upstream_member_card.py --upstream <v0.1.150 源码 checkout> --node <node> --esbuild <esbuild>`。[脚本](../tests/upstream_member_card.py) · [场景](../tests/upstream_member_card.mjs) · [机器可读结果](../tests/member-card-20261201.json)

## 边界

- 未实测原生图形界面：桌面与手机的「我在本群的资料」页面没有在本服务上点过；换头像所依赖的账号公共资源上传服务不在本服务内，因此群头像的写入走文档路由，读取、改昵称与恢复头像走原版客户端代码。
- 未实现组织通讯录：个人部署不下发企业实名、部门与外部标识，也不做跨组织隔离（因为没有组织维度）。
- 本服务不改写历史消息体，也不在服务端重写作者名；显示名依赖客户端按成员列表解析，这与固定客户端的实现一致。
- 后端的单元与 HTTP 契约测试在 `test_member_cards.py`（7 项）：群昵称与账号名分离、跨群隔离、恢复默认、写权限、私聊拒绝、字段形状与重放、历史与归属不变。
