# 持久预览伙伴运行器（多伙伴并发）

这个切片把已有的伙伴登记、项目管理、任务队列、执行凭据和原生 Claude Code 串成一条可复核的多运行器闭环。操作员用现有 supervisor 路由建立项目和群、登记多个伙伴，再给每个伙伴签发各自的执行凭据，每个伙伴用自己的私有配置和状态目录启动一个常驻运行器。多个运行器可以在同一台主机上并发，也可以在不同授权设备上通过相同的出站 HTTP 契约运行。

每个运行器只领取自己伙伴的任务，用操作员授权的原生 Claude Code 执行、回帖，并按「伙伴、房间、话题根」保存原生会话。进程重启后，同一房间的下一个任务继续原来的会话；不同伙伴、不同房间、不同话题的会话互不混用。停止一个伙伴的排队任务不会影响另一个伙伴正在执行的任务。

## 模型配置：环境引用优先

新增的 **环境引用** 模式只读取运行器进程继承的操作员环境，不把网关地址或凭据写进任何文件：

```json
{"model_env": true}
```

也可以显式指定变量名：

```json
{"model_env": {"base_url": "PREVIEW_GATEWAY_URL", "token": "PREVIEW_GATEWAY_TOKEN"}}
```

运行器把解析后的值只放进原生子进程的环境，回执和日志都不包含这些值。已有的 `settings_file` 私有设置文件继续兼容，格式与之前完全相同；环境引用模式不会读取这类文件。两类配置互斥，不能同时出现。

## 复用的部分

| 环节 | 复用的现有组件 |
| --- | --- |
| 身份、伙伴与项目 | `selfhost/chat/store.py`、`supervisor.py`、`runner_api.py` |
| 群/派单/停止/审核 | 现有 `/selfhost/v1/projects/...` 与 `/v1/conversations/...` 路由 |
| 原生模型会话 | `selfhost/runner/text_runner.py`、`model_adapters.py`、`text_only_proxy.py` |
| 领取、续租与结算 | `selfhost/runner/text_runner.py` 的 `Worker` |
| 文件工具（可选） | `selfhost/runner/project_tools.py` 与 `selfhost/chat/delivery.py` |

`selfhost/runner/preview_agent.py` 只增加操作员配置校验、设备标签、私有状态目录、按房间持久化、停止/接管处理和脱敏回执；领取、续租、模型调用与结算仍由原 `Worker` 完成。

## 操作员接口

```sh
python selfhost/runner/preview_agent.py \
  --config /absolute/private/runner.json \
  --token-file /absolute/private/runner.token \
  --state /absolute/private/state \
  [--receipt /absolute/private/receipt.jsonl] [--once] [--check]
```

`--example-config` 打印可直接交给 release/task-ui 填写的模板。`--check` 只校验配置、模型引用、原生二进制和凭据格式，不领取任务；输出会说明 `modelConfig` 是 `environment` 还是 `settings-file`，并带上设备标签。凭据文件要求当前账号所有且权限 `0600`，状态目录 `0700`，配置不得含 `_` 前缀的保留键。

```json
{
  "base_url": "http://127.0.0.1:3018",
  "actor_id": "00000000-0000-0000-0000-000000000000",
  "role": "Implementation engineer",
  "device": "linux-a",
  "harness": "claude",
  "binary": "/absolute/path/to/native/claude",
  "model": "tencent-cloud/deepseek-v4.1-flash-1017[1m]",
  "model_env": true,
  "instructions": "Follow CURRENT_TASK exactly. Return exactly one JSON object with text and mentions.",
  "members": {},
  "project_files": false
}
```

任务来自现有派单接口，例如：

```http
POST /selfhost/v1/projects/{project}/rooms/{room}/tasks
Authorization: Bearer <manager grant>
{"operationId":"...","targetId":"<partner actor id>","text":"<bounded task>"}
```

停止任务使用现有聊天控制路由；排队中的任务立即结算为 `cancelled`，正在执行的任务在运行器下一次心跳得到 `409 STALE_EXECUTOR` 后结束，不会开始付费模型轮次：

```http
POST /v1/conversations/{room}/executions/{execution}/control?runEpoch={epoch}
Authorization: Bearer <owner token>
{"operationId":"...","action":"stop"}
```

`--receipt` 把每个事件写成脱敏 JSONL：原生会话编号、任务编号和房间编号都替换为 SHA-256 摘要，并带上设备标签。

## 定向验收

`selfhost/tests/harness/preview_agent_e2e.py` 通过 supervisor 路由建立用户、两个伙伴、项目和两个群，给两个伙伴分别签发执行凭据，然后在同一台主机上并发启动两个运行器（`linux-a` 与 `linux-b`）：

- 同一房间内两个伙伴各自完成第一个任务，得到不同的原生会话；
- 同一伙伴在同一房间的话题任务使用独立会话；
- 停止并重启 `linux-a` 运行器后，同一房间的下一项任务继续原来的主会话；
- `linux-b` 在 `linux-a` 重启期间继续完成自己的第二项任务；
- 给 `linux-a` 派发一项排队任务后立即停止，任务结算为 `cancelled` 且没有回复；重启后第二房间的新任务使用独立会话；
- 用 supervisor 审核接口记录 `accepted`。

```sh
python selfhost/tests/harness/preview_agent_e2e.py \
  --dir /absolute/private/parent \
  --claude /absolute/path/to/native/claude \
  --model 'tencent-cloud/deepseek-v4.1-flash-1017[1m]' \
  --output /absolute/private/acceptance
```

本次 Linux 实测（2026-12-02）使用真实 `tencent-cloud/deepseek-v4.1-flash-1017[1m]` 网关（只经继承环境引用）和原生 Claude Code 2.1.312，19.1 秒完成 6 个任务并取消 1 个：

| 复核项 | 实际值 |
| --- | --- |
| 结果 | `PASS` |
| 运行器 | 2 个伙伴并发，设备 `linux-a` / `linux-b` |
| 任务 | 6 个完成，1 个排队任务取消 |
| 同房间续聊 | `linux-a` 主会话在重启后复用；`linux-b` 主会话复用 |
| 话题隔离 | 同一伙伴的话题会话与主会话不同 |
| 伙伴/房间隔离 | 两个伙伴、第二房间的会话摘要互不相同 |
| 模型配置 | `environment`，无 `settings_file` |
| 取消 | `cancelled`，无回复 |
| 群外审核 | `accepted` |
| 回执 | 仅角色、设备、状态、耗时、内容标记与 SHA-256 摘要 |

完整脱敏回执见[验收回执](../tests/harness/preview_agent-receipt.json)。不调用模型的快速契约检查覆盖环境引用、设置文件兼容、设备标签、脱敏和停止/接管路径：

```sh
python -m unittest selfhost.tests.harness.preview_agent_contract -v
```

## 缺失的接口契约

以下限制没有通过放宽权限来绕过：

- **领取没有房间过滤。** `POST /selfhost/v1/runner/claim` 只按伙伴和项目领取，普通 runner 凭据是项目级的。房间隔离靠会话 lane 实现，不是靠领取范围；领取层限定房间需要新增契约或使用房间级 slot 凭据。运行器不会静默丢弃其它房间的任务。
- **设备只是标签，不是独立凭据。** 每次领取仍由该伙伴的 runner 凭据授权；`device` 只进入回执，用于区分同一伙伴的不同执行机。跨设备审批和证明需要各自的设备身份契约。
- **没有运行器身份/房间发现路由。** `--check` 只能离线校验配置、模型引用、原生二进制和凭据格式。
- **停止运行中的任务依赖现有停止语义。** 排队任务立即取消；运行中的任务在下一次心跳得到 `409 STALE_EXECUTOR`，服务端在租约到期后结算为 `cancelled`。运行器会尽力发送 `cancel` 并报告取消，但不会在没有新契约的情况下改变服务端结算规则。
- **Node supervisor MCP 适配器未运行。** 其 `npm` 依赖不能离线取得；验收直接使用同一组 supervisor HTTP 路由。

## 其它边界

- 仅回环 HTTP，不开放公网端口、TLS 或图形界面；不调用官方 Cindy 服务。
- 默认是纯文本任务；`project_files` 打开时沿用现有交付层的 `txt/md/html/css/json` 限制。
- `workspace_tools: true` 是 M01 第一版产品链的 Claude Code 任务本地工具：仅允许固定 `artifact.md` 的 `mcp__project__*` 文件动作，不开放 shell、内置文件工具或任意路径。
- 真实模型验收为显式启用的独立脚本，不计入默认单元测试。
- 覆盖两个伙伴、两个房间、一次话题、两次进程重启和一次排队取消；两小时长跑、服务端重启、桌面/手机界面和公网账号仍需各自验收。

## 上游关系

Cindy 桌面端把项目工作目录、伙伴会话编号和回复文件交给原有适配器；本切片沿用这些接入点，把会话续聊、角色隔离和停止放在自建执行器与服务端校验。[Claude Code 适配器](https://github.com/makecindy/cindy/blob/49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815/packages/maker-core/src/agents/claude-code/index.ts) · [Codex 适配器](https://github.com/makecindy/cindy/blob/49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815/packages/maker-core/src/agents/codex/index.ts) · [群聊客户端](https://github.com/makecindy/cindy/blob/49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815/apps/desktop/src/main/maker-ipc/chatServer.ts)
