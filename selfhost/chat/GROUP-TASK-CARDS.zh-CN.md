# 群里的 Cindy：任务卡（§9 第五片）

前四片让每个群有一个公共 Cindy、按成员绑定执行电脑、回答带 `actingFor`、电脑离线时提示。本片补上把任务进度写回群里的那张卡：运行回合的电脑以 Cindy 身份发一张 `cindy.task` 卡，并在任务状态变化时原地编辑同一条消息。

> 本片从 `aindy-integration-20261201` 的未提交候选移植（8 个 scoped 文件，基线 `4ca6d3c6`）。旧树只读，未改动；移植时修正了「仅凭 `actingFor` 即可改卡」的设备越权缺陷，见下文「设备绑定」。

## 固定上游 v0.1.150 的契约

- 卡片构造：`packages/maker-shared/src/botGroupTask.ts` 的 `BOT_GROUP_LIVE_TASK_SCHEMA_REVISION = 2` 与 `buildBotGroupLiveTaskCard`（`type: 'card'`、`namespace: 'cindy.task'`、`schemaRevision: 2`、`fallback`、`data: {taskId, deviceId, title, state, requesterName, botName, prUrl?, summary?}`）。
- 发卡：`apps/desktop/src/main/maker-ipc/groupTaskCards.ts` 以执行电脑身份 `POST /conversations/:roomId/messages`，body 为 `{operationId: 'task-card:<executionId>:<taskId>', content: [cardBlock], mentions: [], threadRootId?}`。
- 改卡：`PATCH /conversations/:roomId/messages/:messageId`，body 为 `{operationId: 'task-card:<messageId>:<revision>', expectedRevision, content: [cardBlock(next)]}`，读回 `{revision}`。`refusal` 把 403/404/409/410 视为「这张卡不再归我」，停止跟进。
- 文档状态：`running / waiting / idle / failed`；`idle`、`failed` 是文档中的终态更新。

## 服务端实现

- **发卡**：`POST /conversations/:roomId/messages` 在 `X-Chat-Actor` 为群里的公共 Cindy 且与登录账号不同时转给 `post_as_assistant`。它要求 Cindy 在该群启用、请求人此刻有一个 `running` 且租约未过期的该 Cindy 回合；没有则 `409 NO_ACTIVE_EXECUTION`。body 只接受 `operationId / content / mentions / threadRootId`，且 `content` 必须恰好是一个 `card` 块——Cindy 不能借这条路由写普通文字（`400 INVALID_PARAMS`）。
- **卡片块**：`check_card` 只允许 `type / namespace / schemaRevision / data / fallback`，`namespace` 为 1–120 字符串、`schemaRevision` 为正整数、`data` 为对象、单块编码不超过 16000 字节；其余字段原样保存，服务端不解释 `cindy.task` 的 `data`。
- **不派工**：含卡的消息写入并广播 `message.created` 后直接返回，不建立回合、不开讨论圈、不写 `message_deferrals`。
- **归属**：卡片以 `acting_for = 请求人` 写入，消息体带 `actingFor: {actorId, name}`，作者仍是 Cindy。
- **改卡**：`PATCH /conversations/:roomId/messages/:messageId` 只接受 `{operationId, expectedRevision, content}`，要求消息未删除、作者就是调用者、当前内容本就是单张卡、`expectedRevision` 等于当前 `revision`（否则 `409 EDIT_CONFLICT`，`error.details.revision` 为实际值）。成功时 `revision + 1`、广播 `message.updated`、返回 `{revision}`。
- **幂等**：发卡与改卡都走既有的 `(actor, path, operationId)` 回执表，重放返回同一结果，不会多出一张卡或重复加 revision。

## 设备绑定（移植时修正的缺陷）

旧候选的 `edit_message` 只校验：

```python
current["authorId"] == actor
(current.get("actingFor") or {}).get("actorId") == user
```

这允许同一账号的**任意**设备（`user` 相同、`X-Chat-Actor` 为 Cindy）编辑另一台电脑持有的卡。移植版新增服务端绑定表：

```sql
CREATE TABLE IF NOT EXISTS message_card_devices (
    message TEXT PRIMARY KEY REFERENCES messages(id), room TEXT NOT NULL REFERENCES rooms(id),
    actor TEXT NOT NULL REFERENCES actors(id), device TEXT
);
```

- 发卡时在同一个写事务里记录 `(message, room, 请求人, 会话设备)`。设备来自已签发的登录会话，不由卡片 `data.deviceId` 决定。
- 改卡时若绑定行的设备非空，则要求当前请求的会话设备与它一致，否则 `403 DEVICE_NOT_ASSIGNED`。
- 非设备模式发卡也会保存一条绑定记录，设备字段为空；请求人仍可编辑。缺少整条绑定记录的历史卡保留可读，编辑与重试须有可核实的归属。
- 因此：同账号另一台电脑 403；其他账号 403（`actingFor` 不匹配）；绑定电脑在回合结束后仍可写文档终态（`idle` / `failed`），因为绑定不依赖租约仍存活。

## 静态复核后的防御性修复

**1. 公共 Cindy 的路由例外只覆盖需要它的写操作。** 旧实现把 `X-Chat-Actor` 为公共 Cindy 的请求整体放行，且例外未按方法收窄：`GET /conversations/:room/messages` 会以 Cindy 的身份通过成员检查，等于任何已登录账号都能借 Cindy 读群消息。现在 `assistant_write` 只允许：

- `POST /executions/claim`（请求人的电脑领取 Cindy 的回合）；
- `POST /conversations/:room/executions/:id`（完成、失败或心跳该回合）；
- `POST /conversations/:room/messages`（发任务卡）；
- `PATCH /conversations/:room/messages/:id`（改任务卡）。

其他方法（尤其是所有读取）落回普通人类账号的群成员检查；以 Cindy 身份读取返回 `403 ACTOR_NOT_OWNED`，非成员读取返回 `403 NOT_MEMBER`。

**2. 幂等回执先授权再披露。** 总控集成时将内容冲突检查移到授权之后。 旧实现先返回已存回执，再进入 `post_as_assistant` / `edit_message` 的授权；知道 operationId 与请求体的成员可以借此跳过 `actingFor`、设备绑定和任务卡检查。现在发卡与改卡的回执在披露前调用 `authorize_card_receipt`：要求人类请求人仍是群成员、`X-Chat-Actor` 是该群公共 Cindy、卡片作者是 Cindy、`actingFor` 是请求人、绑定设备匹配（若有）、当前内容确实是单张 `cindy.task` 卡。执行完成回执原本就在披露前经过 `authorize_assistant_execution`，本次复核确认并加测。普通人类消息的回执路径不受影响，仍按原 `(actor, path, operationId)` 幂等。

绑定电脑在回合结束后重放发卡/改卡仍返回同一张卡与同一 revision（文档中的 post-completion 重试语义）；换一台电脑、换账号或非成员在披露前被拒绝。

## 验证（本工作树，2026-12-02）

**有界 Python 真实 HTTP 测试**（`aiohttp` `TestClient`→`TestServer`，合成账号/伙伴/群，无模型、无外部服务）：

```sh
cd selfhost/chat
python -m unittest -v \
  test_group_assistant.GroupAssistant.test_a_card_reports_on_the_running_turn \
  test_group_assistant.GroupAssistant.test_a_card_is_edited_at_the_revision_last_seen \
  test_group_assistant.GroupAssistant.test_a_plain_members_turn_keeps_its_card \
  test_group_assistant.GroupAssistant.test_assistant_identity_cannot_read_group_messages \
  test_group_assistant.GroupAssistant.test_ordinary_message_replay_keeps_idempotency \
  test_group_assistant.GroupAssistantDevice.test_only_the_computer_running_the_turn_writes_its_card \
  test_group_assistant.GroupAssistantDevice.test_only_the_bound_computer_keeps_the_card_current \
  test_group_assistant.GroupAssistantDevice.test_card_receipt_requires_the_bound_device \
  test_group_assistant.GroupAssistantDevice.test_execution_receipt_replay_from_another_device_is_refused
```

结果：**9/9 通过，97.181 秒**。新增：以 Cindy 身份读群 403、非成员读群 403、成员本人读群 200；同账号另一台电脑重放发卡/改卡回执 403 `DEVICE_NOT_ASSIGNED`、其他成员 403 `FORBIDDEN`、非成员 403 `NOT_MEMBER`、绑定电脑重放返回同一卡与 revision；普通人类消息重放仍幂等；执行完成回执换设备重放 403。

**受影响模块冒烟**（无 `AINDY_GROUP_ASSISTANT*` 进程环境）：

```sh
python -m unittest -v test_assistant_device_review test_contract
```

结果：**10/10 通过，136.964 秒**。

**固定 v0.1.150 未修改移动客户端真实回环 HTTPS/SQLite**：

```sh
python selfhost/tests/upstream_group_assistant_device.py \
  --upstream <fixed v0.1.150 checkout> --node <node> --esbuild <esbuild> --openssl <openssl>
```

结果：**PASS，79 次 HTTP 请求**，覆盖持租约电脑发卡/改卡、同账号另一台电脑 403、其他账号 403、重放不重复加 revision、过期 revision 409、绑定电脑写 `failed` 终态。

机器可读结果见[任务卡回执](../tests/group-task-cards-20261202.json)。

## 边界

- 服务端按「已发送」保存卡片，不校验 `cindy.task` 的 `data`；坏卡由客户端退回 `fallback`。
- revision 只按消息递增，没有跨设备冲突合并；过期编辑直接 409，由写入方丢弃该卡。
- 只有 `cindy.task` 走新路由；以真人或其他伙伴身份发别的 `card`（如 `cindy.thread-share`）未实现，非 `cindy.task` 的 card 块仍是原来的 `INVALID_PARAMS`。
- 设备绑定是「发卡会话的设备」，不是独立设备凭据；跨设备审批、卡片附件、卡片话题内的后续消息与真实任务执行未实现。
- 未运行完整 32 模块后端回归；按任务要求只跑有界定向测试。共享的 `docs/VERIFICATION.zh-CN.md` 未改，避免与集成方的验证记录冲突。
- 真实桌面/手机图形界面、真机、真实模型与人工验收未做；80 项矩阵维持 10 已验 / 13 局部 / 57 未验。
