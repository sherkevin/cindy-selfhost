# 伙伴执行凭据

每个运行器领取一个项目中一名伙伴的任务。它可以读取当前任务所在话题、续租和回报结果。运行器通过出站 HTTP 访问服务。跨机器部署时使用受信任的 HTTPS，在服务端保留账号和项目管理凭据。

## 签发和撤销

先用项目管理命令建立项目、批准伙伴并建群。服务端在已有项目数据库上签发，输出只包含凭据编号、项目、伙伴和到期时间。凭据写入新文件，已有文件会报错。默认 7 天到期，支持 1 至 90 天。将文件放入只有相应运行器用户可读的目录。Windows 按目录 ACL 控制访问。

```sh
python chat/runner_api.py --db PATH grant PROJECT_ID BOT_ID --days 7 --token-file TOKEN_FILE
python chat/runner_api.py --db PATH grant PROJECT_ID BOT_ID --room ROOM_ID --days 7 --token-file TOKEN_FILE
python chat/runner_api.py --db PATH revoke PROJECT_ID GRANT_ID
```

省略 `--room` 时凭据仍覆盖整个项目，与旧版本相同。指定 `--room` 时，签发会校验该群属于此项目、伙伴是该群当前有效成员且未被封禁；凭据之后只能领取该群的任务，只能读取该群的话题历史与执行结果，不能用其它群的执行编号读写。项目级凭据、既有数据库和招募主机签发的群级凭据保持原行为：旧数据库在启动时补上可空的 `room` 列，招募凭据继续使用招募槽记录的房间。

每一次领取（含重试）、读上下文、续租、结算、文件工具与招募操作，都会先经过同一个群授权门。伙伴通过正常退群或被封禁的接口离开所选群后，该凭据返回 `403 ROOM_NOT_AUTHORIZED`，不区分是退群还是封禁；同一伙伴在其它授权房间的凭据仍可工作。项目级凭据与招募槽凭据不经过这道手动群授权门，保持原有语义。

### 日常管理与凭据轮换

```sh
python chat/runner_api.py --db PATH list PROJECT [--bot BOT] [--room ROOM] [--include-revoked]
python chat/runner_api.py --db PATH show PROJECT GRANT_ID
python chat/runner_api.py --db PATH revoke PROJECT GRANT_ID
```

`list` 与 `show` 只返回脱敏范围：`scope`（`project` 或 `room`）、`roomId` / `roomName`、`botId` / `botName`、`status`（`active` / `revoked` / `expired`）、`authorized`（当前是否满足该群的授权门）和到期时间；不包含凭据摘要或明文令牌。有效房间统一取 `COALESCE(recruit_slots.room, runner_grants.room)`：招募槽凭据与手工群授权一样显示其实际房间（`scope=room`），`list --bot` 带出房间，`list --room` 能查到该房间的记录；只有没有任何房间的传统项目级凭据显示 `scope=project`、`roomId=null`。轮换时先用 `grant` 签发新凭据，再用 `list` 核对，最后用 `revoke` 逐条撤销旧凭据。被撤销或过期的凭据不能再领取；其他群、其他项目和项目级凭据不受影响。伙伴退群、被移除、访问权限设为 `none` 或被封禁后，所选群凭据的 `authorized` 变为 `false`，下一次领取、读取或结算返回 `403 ROOM_NOT_AUTHORIZED`。

工作机只需要自己的 `rnr_` 凭据，HTTP 请求通过 `Authorization: Bearer <token>` 传递。每次请求复核令牌有效期、撤销状态及伙伴的项目授权。群成员权限随任务读取和结算复查。SQLite 只存令牌摘要。过期或撤销不取消已经产生的项目任务，队列租约期满后可由其他有效运行器接管。

## 请求

所有路径以 `/selfhost/v1/runner` 开头。写请求使用 JSON。单个操作的网络重试使用原来的 `operationId` 与原请求体。不同操作使用不同编号，同名操作与执行器在不同凭据下相互独立。单次租约 90 秒。API 返回的 `epoch` 是领取批次，新执行器接管后会增大。

| 操作 | 路径 | 内容与返回 |
| --- | --- | --- |
| 领取 | POST `/claim` | `{"operationId":"claim-1","executorId":"worker-1"}`。返回 `{"execution":null}` 或现有执行记录，含 `id`、`conversation_id`、`source_message_id`、`bot_id`、`epoch`。 |
| 读上下文 | GET `/executions/{id}/context?executorId=worker-1&epoch=1` | 有效租约可读取 `execution, room, members, message, history`。历史按序号升序，包含触发消息，上限 50 条。主群只含主群消息，子话题包含首帖及最近 49 条回复。 |
| 续租 | POST `/executions/{id}` | 提交新 `operationId`、当次 `executorId`、整数 `epoch` 和 `action:"heartbeat"`。活跃任务定期发新心跳。相同心跳的重试保留原到期时间。 |
| 结算 | POST `/executions/{id}` | 同样四个字段，`action` 取 `complete`、`fail` 或 `cancel`。完成时可附 `content:[{"type":"text","text":"..."}]` 和 `mentions:["伙伴 ID"]`，成功返回 `{}`。 |

只有相同凭据、执行器标识和领取批次的当前租约可读写。结算结果、回复和下一位伙伴的入队在同一事务中保存。成功结算的相同请求可在回复丢失或服务重启后重放，群里只出现一次回复。返回 `STALE_EXECUTOR` 时停止该批次的工作。相同操作编号对应不同请求时返回 `OPERATION_CONFLICT`。

群成员点「停止」后，下一次心跳会返回 `409 STALE_EXECUTOR`，这是让本批次停下的信号：不要再调用模型，用同一个执行器标识和批次发 `action:"cancel"` 结束它；此时再发 `complete` 会得到 `409 EXECUTION_STOPPING`，内容不会进入群。若运行器已失联，租约到期后服务会自动把这条执行结算为已取消。

## 复验

从 `selfhost/chat` 目录运行。测试使用临时 SQLite 数据库、本机 HTTP 服务与合成身份。

```sh
python -m pip install -r requirements.txt
python -m unittest -v test_runner_api
python -m unittest discover -q
```

测试覆盖跨项目队首、同名执行器、限界话题历史、到期接管、原生队列与受限租约隔离、撤销与成员变更、两个服务连接竞争、重启后结算去重与下一位伙伴入队。模型调用及跨机器运行另由运行器的端到端验收覆盖。
