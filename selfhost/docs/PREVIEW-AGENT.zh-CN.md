# 持久预览伙伴运行器

这个切片把已有的伙伴登记、项目管理、任务队列、执行凭据和原生 Claude Code 串成一条可复核的持久闭环。操作员先用现有 supervisor 路由建立项目和群、登记伙伴，再给该伙伴签发一个执行凭据，然后运行本命令。命令常驻领取这个伙伴的任意有界任务，用操作员授权的原生 Claude Code 执行、回帖，并按房间保存原生会话；进程重启后，同一房间的下一个任务继续原来的会话。

没有第二个聊天后端，也没有面向用户的脚本化负责人。群聊文本不能选择可执行文件、模型、授权目录以外的文件或命令。配置由操作员私有保存；`settings_file` 是可选的私有模型配置引用，`selfhost/models` 拥有该文件，本命令只读取其路径。

## 复用的部分

| 环节 | 复用的现有组件 |
| --- | --- |
| 身份、伙伴与项目 | `selfhost/chat/store.py`、`supervisor.py`、`runner_api.py` |
| 群/派单/审核 | 现有 `/selfhost/v1/projects/...` 路由 |
| 原生模型会话 | `selfhost/runner/text_runner.py`、`model_adapters.py`、`text_only_proxy.py` |
| 领取、续租与结算 | `selfhost/runner/text_runner.py` 的 `Worker` |
| 文件工具（可选） | `selfhost/runner/project_tools.py` 与 `selfhost/chat/delivery.py` |

`selfhost/runner/preview_agent.py` 只增加操作员配置校验、私有状态目录、按房间持久化和脱敏回执；领取、续租、模型调用与结算仍由原 `Worker` 完成。

## 操作员接口

```sh
python selfhost/runner/preview_agent.py \
  --config /absolute/private/runner.json \
  --token-file /absolute/private/runner.token \
  --state /absolute/private/state \
  [--receipt /absolute/private/receipt.jsonl] [--once] [--check]
```

`--example-config` 打印可直接交给 release/task-ui 填写的模板。`--check` 只校验配置、模型引用、原生二进制和凭据格式，不领取任务。凭据文件要求当前账号所有且权限 `0600`，状态目录 `0700`，配置不得含 `_` 前缀的保留键。

```json
{
  "base_url": "http://127.0.0.1:3018",
  "actor_id": "00000000-0000-0000-0000-000000000000",
  "role": "Implementation engineer",
  "harness": "claude",
  "binary": "/absolute/path/to/native/claude",
  "model": "tencent-cloud/deepseek-v4.1-flash-1017[1m]",
  "settings_file": "/absolute/private/operator-model-settings.json",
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

运行器领取后按任务所在房间执行；会话按「伙伴、房间、话题根」保存，因此同一房间续聊、不同房间互不混用。`--receipt` 把每个事件写成脱敏 JSONL：原生会话编号、任务编号和房间编号都替换为 SHA-256 摘要。

## 定向验收

`selfhost/tests/harness/preview_agent_e2e.py` 通过 supervisor 路由建立用户、伙伴、项目和两个群，给伙伴签发执行凭据，然后：

- 向 A 群派发两个不同任务提示，两个任务之间终止并重启运行器，第二次必须续用同一原生会话；
- 向 B 群派发第三个任务，必须得到不同的原生会话；
- 用 supervisor 审核接口记录 `accepted`；
- 回执只含角色、状态、耗时、内容标记和摘要。

```sh
python selfhost/tests/harness/preview_agent_e2e.py \
  --dir /absolute/private/parent \
  --claude /absolute/path/to/native/claude \
  --model 'tencent-cloud/deepseek-v4.1-flash-1017[1m]' \
  --output /absolute/private/acceptance
```

本次 Linux 实测（2026-12-02）使用真实 `tencent-cloud/deepseek-v4.1-flash-1017[1m]` 网关和原生 Claude Code 2.1.312，11.5 秒完成 3 个任务：

| 复核项 | 实际值 |
| --- | --- |
| 结果 | `PASS` |
| 任务 | 3 个派发、3 个完成 |
| 重启 | 1 次；A 群两个任务共用一个原生会话 |
| 房间隔离 | A 群会话摘要与 B 群不同 |
| 任务提示 | `PREVIEW_ALPHA_READY`、`PREVIEW_ALPHA_SECOND`、`PREVIEW_BETA_READY` |
| 群外审核 | `accepted` |
| 回执 | 仅角色、状态、耗时、内容标记与 SHA-256 摘要 |

完整脱敏回执见[验收回执](../tests/harness/preview_agent-receipt.json)。不调用模型的快速契约检查覆盖配置校验、脱敏和离线 `--check`：

```sh
python -m unittest selfhost.tests.harness.preview_agent_contract -v
```

## 缺失的接口契约

以下限制没有通过放宽权限来绕过：

- **领取没有房间过滤。** `POST /selfhost/v1/runner/claim` 只按伙伴和项目领取，普通 runner 凭据是项目级的。房间隔离目前靠会话 lane 实现，不是靠领取范围。若要在领取层限定房间，需要新增房间过滤契约，或使用招募主机签发的房间级 slot 凭据；本命令不会静默丢弃其它房间的任务。
- **没有运行器身份/房间发现路由。** `--check` 只能离线校验配置、模型引用、原生二进制和凭据格式，不能在线确认凭据仍有效或伙伴仍在群中；第一次领取/读上下文才会暴露。
- **没有预览专用的建群/派单路由。** 项目、群、伙伴和任务都使用现有 supervisor 路由。
- **Node supervisor MCP 适配器未运行。** 其 `npm` 依赖不能离线取得；验收直接使用同一组 supervisor HTTP 路由。

## 其它边界

- 仅回环 HTTP，不开放公网端口、TLS 或图形界面；不调用官方 Cindy 服务。
- 默认是纯文本任务；`project_files` 打开时沿用现有交付层的 `txt/md/html/css/json` 限制。
- 真实模型验收为显式启用的独立脚本，不计入默认单元测试。
- 覆盖一次进程重启和两个房间；两小时长跑、服务端重启、桌面/手机界面和公网账号仍需各自验收。

## 上游关系

Cindy 桌面端把项目工作目录、伙伴会话编号和回复文件交给原有适配器；本切片沿用这些接入点，把会话续聊和角色隔离放在自建执行器与服务端校验。[Claude Code 适配器](https://github.com/makecindy/cindy/blob/49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815/packages/maker-core/src/agents/claude-code/index.ts) · [Codex 适配器](https://github.com/makecindy/cindy/blob/49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815/packages/maker-core/src/agents/codex/index.ts) · [群聊客户端](https://github.com/makecindy/cindy/blob/49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815/apps/desktop/src/main/maker-ipc/chatServer.ts)
