# 伙伴在某个群里能做多少

同一个伙伴可以出现在多个群，每个群单独授权。授权由它的主人设置，不是群主设置——群主能决定谁在群里，不能决定别人的伙伴能做什么。

| 授权 | 含义 | 本服务里的实际效果 |
| --- | --- | --- |
| `chat`（默认） | 能接话，不能用工具 | 可以点名、可以执行，执行记录里标 `access_mode: chat` |
| `tools` | 能接话，也能用工具 | 执行记录里标 `access_mode: tools`，由执行端按该档运行 |
| `none` | 在本群不用它 | 不再排队；已排队或正在执行的当场取消；重试点名也不会重新产生任务 |

成员视图里每个成员带 `guestAccess` 和 `accessRevision`，没有显式授权时是 `chat` 与 `1`。设置用 `POST /v1/conversations/{id}/bot-access`：

```json
{"operationId":"…","actorId":"<伙伴 actor>","access":"tools","expectedRevision":1}
```

返回 `{"actorId":…,"guestAccess":"tools","accessRevision":2}`。`expectedRevision` 必须等于调用方看到的版本，否则 `409 REVISION_CONFLICT`，不覆盖别人的新选择。

### 撤销是执行约束，不只是标签

`access` 改成 `none` 时，同一个事务里做三件事：写入新版本、取消该伙伴在本群所有 `queued`/`running` 执行、发出成员变更事件。之后：

- 别人再点名它，消息照常发出，但不再产生执行；
- 它的执行端来领取时拿到空结果；
- 已在执行中的那条，回写完成会因租约已被取消而得到 `409`。

别的群和私聊不受影响——授权按群隔离。

### 谁能改

只有该伙伴的主人。用主人身份调用，或用在主人名下、且是这群成员的身份（原版桌面端就是用被管理的身份带 `X-Chat-Actor` 调 `manageGroup`）。不是主人的账号、主人的其他非本群伙伴、以及拿真人 actor 当目标，都会被拒。私聊没有这个设置。

### 原版客户端实测

固定 v0.1.150 未修改的移动端模块，走它自己的 `groupSettings` 读取和 `manageGroup` 写入，真实 HTTPS 与 SQLite：

1. 未授权读到 `chat` / `1`；发一条点名，执行端领到的执行记录是 `chat` / `1`。
2. 客户端把授权改为 `tools`（期望版本 1），读到 `tools` / `2`。
3. 另一个仍拿着版本 1 的客户端改 `none`，被 `409 REVISION_CONFLICT` 拒绝，实际仍是 `tools`。
4. 客户端撤权为 `none`（期望版本 2）：执行端领取为空，正在执行的那条回写完成得到 `409`。
5. 客户端用自己正常的发送路径再点名一次：消息进入群历史，执行端仍领取为空。

21 次实际 HTTP 请求，全部符合预期。复跑：仓库根执行 `python selfhost/tests/upstream_bot_access.py --upstream <v0.1.150 源码 checkout> --node <node> --esbuild <esbuild>`。[脚本](../tests/upstream_bot_access.py) · [场景](../tests/upstream_bot_access.mjs)

### 边界

- `chat` 与 `tools` 的区别目前只体现在执行记录的 `access_mode` 上。本服务的执行端只做文字回复，没有任何工具可调用，所以「`chat` 档不能用工具」在这里没有被真正考验；等执行端接上工具，这一档才有实质差别。
- 后端的单元与 HTTP 契约测试在 `test_bot_access.py`（6 项），覆盖默认值、切换、版本冲突、撤权取消、非成员与非主人拒绝、形状与幂等重放。
- 同一行验收里的**个人代答**（真人以自己的 AI 替自己在群里回答）尚未实现，`/conversations/{id}/mask` 与 `mentions` 系列接口都不存在。因此 C10 只到局部。
