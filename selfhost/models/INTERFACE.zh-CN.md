# 模型配置与启动接口 v1（agents/task UI 集成约定）

本文件是 `selfhost/models` 对预览 Agent/任务界面暴露的稳定私有接口。接口只负责"选一个已配置模型，并启动/续聊原生 Claude Code"；它不渲染界面、不接收密钥，也不把端点或凭据放进前端或命令行。

- `interfaceVersion = 1`（`selfhost.models.service.INTERFACE_VERSION`）
- 配置目录：`CINDY_MODEL_CONFIG_DIR`，缺省 `~/.config/cindy/models`，权限必须 `0700`
- 模块：`selfhost/models/model_config.py`（配置）、`native_claude.py`（启动器）、`service.py`（稳定 API）、`model_cli.py`（JSON CLI）
- 现有 `verify_model.py` 保留为更深的单模型验证工具；日常启动不需要它

## 1. 不泄露凭据的边界

前后端之间只传以下内容：

| 字段 | 例子 | 说明 |
| --- | --- | --- |
| `profileId` | `deepseek-preview` | 私有配置目录里的文件名（不含 `.json`） |
| `model`（可选） | `tencent-cloud/deepseek-v4.1-flash-1017[1m]` | 必须在该配置的 `allowedModels` 内 |
| `prompt` | 任务文字 | CLI 通过 stdin 传入，不放进 argv |
| `stateDir` | `/data3/.../tasks/123/model` | 绝对路径，`0700`，一次任务一个 |
| `workspace`（可选） | `/data3/.../project` | 绝对路径；缺省为 `stateDir/workspace` |
| `tools`（可选） | `Read,Write` | 显式授权；缺省不开放工具 |

后端自己解析配置文件和 `ANTHROPIC_*` 环境引用。**不要**把 `ANTHROPIC_AUTH_TOKEN`、`ANTHROPIC_API_KEY`、`ANTHROPIC_BASE_URL` 放进 HTTP 请求、前端状态、命令行参数、日志或 Git。

返回结果与错误只包含：模型编号、`endpoint.kind`、`endpoint.originSha256`（16 位）、`credential.source`（变量名或 `settings-file`）、会话编号、模型身份、工具名、耗时、费用和脱敏后的错误分类。原始 stdout/stderr 不入库。

## 2. 私有 profile 配置

目录 `0700`，每个文件 `0600`，文件名 `<id>.json`；`id` 必须匹配 `^[a-z0-9][a-z0-9._-]{0,63}$` 且与文件名一致。模板见 `profile.example.json`。

```json
{
  "schemaVersion": 1,
  "id": "deepseek-preview",
  "name": "Authorized DeepSeek preview",
  "engine": "claude-code",
  "providerId": "deepseek-authorized",
  "providerName": "Authorized DeepSeek gateway",
  "model": "tencent-cloud/deepseek-v4.1-flash-1017[1m]",
  "allowedModels": ["tencent-cloud/deepseek-v4.1-flash-1017[1m]"],
  "env": {
    "ANTHROPIC_BASE_URL": "https://<private-gateway>/...",
    "ANTHROPIC_AUTH_TOKEN": "${ANTHROPIC_AUTH_TOKEN}"
  }
}
```

- `schemaVersion` 当前只接受 `1`；`engine` 当前只接受 `claude-code`。
- `allowedModels` 必须包含默认 `model`，最多 32 项；UI 选择其它模型会被 `MODEL_NOT_ALLOWED` 拒绝。
- `env` 使用原生 Claude Code 契约；`ANTHROPIC_BASE_URL` 必须是 HTTPS（回环 HTTP 允许），不能带 userinfo/query。
- 凭证必须二选一：`ANTHROPIC_AUTH_TOKEN` 或 `ANTHROPIC_API_KEY`。推荐写成 `${ENV_NAME}`，由后端环境解析；字面量只允许放在 `0600` 的私有文件里，绝不能进版本库。
- 该配置保持本次已授权的精确 DeepSeek 路由：模型编号与网关地址都来自这份私有配置，不做默认模型、回退模型或供应商猜测。

## 3. CLI 契约（`model_cli.py`）

所有命令成功时向 stdout 写一个 JSON 对象；失败时向 stderr 写一个 JSON 对象并返回非零。

```sh
python selfhost/models/model_cli.py list --config-dir "$CINDY_MODEL_CONFIG_DIR"
python selfhost/models/model_cli.py show --profile deepseek-preview --config-dir "$CINDY_MODEL_CONFIG_DIR"
python selfhost/models/model_cli.py resolve --profile deepseek-preview [--model MODEL] --config-dir "$CINDY_MODEL_CONFIG_DIR"
python selfhost/models/model_cli.py start --profile deepseek-preview \
  --state-dir /data3/.../tasks/123/model --prompt-file /data3/.../task.prompt \
  --tools Write [--model MODEL] [--workspace DIR] \
  --config-dir "$CINDY_MODEL_CONFIG_DIR"
python selfhost/models/model_cli.py resume --profile deepseek-preview \
  --session-id <uuid> --state-dir /data3/.../tasks/123/model --prompt-file - \
  --config-dir "$CINDY_MODEL_CONFIG_DIR"
```

- `--prompt-file -` 从 stdin 读取；任何情况下都**没有** `--prompt` 文本参数。
- `--tools` 为空表示不开放工具；否则逐项校验并同时传 `--tools/--allowedTools`。
- `--model` 必须属于 `allowedModels`。
- `--max-budget-usd`、`--timeout`、`--max-retries`（默认 0）、`--binary` 均可选。
- `list` 不要求凭证环境变量存在；坏 profile 放在 `errors` 数组里，不会掩藏好 profile。
- `show` 只返回元数据；`resolve` 才实际解析凭证。
- `start` 返回新 `sessionId`；`resume` 必须传同一个 `sessionId` 和同一个 `stateDir`。

### 成功响应

```json
{
  "schemaVersion": 1,
  "interfaceVersion": 1,
  "ok": true,
  "profile": { "id": "...", "model": "...", "allowedModels": ["..."], "endpoint": { "kind": "...", "originSha256": "..." }, "credential": { "kind": "auth_token", "source": "env:ANTHROPIC_AUTH_TOKEN", "declared": true } },
  "selection": { "engine": "claude-code", "providerId": "...", "model": "...", "endpoint": { "kind": "...", "originSha256": "..." }, "credential": { "kind": "auth_token", "source": "env:...", "present": true } },
  "stateDir": "/data3/.../tasks/123/model",
  "result": {
    "operation": "start",
    "sessionId": "3c874189-0e35-4195-a405-5706260f8803",
    "text": "...",
    "modelIdentity": { "match": "exact", "configuredModel": "...", "reportedModels": ["..."], "matchedModel": "..." },
    "numTurns": 2,
    "costUsd": 0.0123,
    "durationMs": 3300.1,
    "toolCalls": [{ "name": "Write", "filePath": "/data3/.../note.txt" }],
    "transcriptFound": true,
    "transcriptSha256": "...",
    "interfaceVersion": 1
  },
  "finishedAt": "2026-12-02T..."
}
```

`list`/`show` 只返回 `profile` 形状（或多条），不包含 `result`/`selection` 的凭证解析结果。端点主机只以 `originSha256` 出现；`credential.source` 只出现变量名或 `settings-file`。

### 错误响应

```json
{
  "schemaVersion": 1,
  "interfaceVersion": 1,
  "ok": false,
  "error": {
    "code": "AUTH_REJECTED",
    "message": "provider rejected the configured credential",
    "status": 401,
    "retryable": false,
    "detail": "[endpoint] ...",
    "sessionId": null
  }
}
```

`detail` 已经脱敏（凭证替换为 `[REDACTED]`，端点替换为 `[endpoint]`）。错误码：

| code | 退出码 | 含义 |
| --- | ---: | --- |
| `PROFILE_NOT_FOUND` | 2 | profile 不存在或 id 不合法 |
| `PROFILE_INSECURE` | 2 | 配置目录/文件权限、symlink、JSON 或大小不合规 |
| `CONFIG_INVALID` | 2 | profile 字段/端点/凭证形状无效 |
| `CREDENTIAL_MISSING` | 2 | profile 引用的环境变量未设置 |
| `MODEL_NOT_ALLOWED` | 2 | 请求的模型不在 `allowedModels` |
| `PROMPT_INVALID` / `INVALID_ARGUMENT` | 2 | prompt 为空/过大/不可读，或 CLI 参数用法错误 |
| `STATE_DIR_INVALID` / `STATE_DIR_INSECURE` / `STATE_DIR_MISSING` | 3 | 状态目录路径/权限/缺少 |
| `STATE_ROUTE_INVALID` / `STATE_ROUTE_MISMATCH` / `STATE_ROUTE_MISSING` | 3 | 路由元数据损坏，或状态目录已绑定到另一供应商/模型 |
| `WORKSPACE_INVALID` | 3 | workspace 不是存在的绝对目录 |
| `SESSION_ID_INVALID` | 3 | 会话编号不是 UUID |
| `SESSION_NOT_FOUND` | 3 | 原生会话记录找不到 |
| `SESSION_ID_MISMATCH` | 3 | CLI 返回的会话编号与请求不符 |
| `TOOLS_INVALID` / `TOOL_DENIED` | 3 | 工具名非法/原生权限拒绝 |
| `ENGINE_MISSING` / `ENGINE_NOT_NATIVE` | 3 | 找不到原生 Claude Code 或不是 ELF |
| `MODEL_IDENTITY_MISSING` / `MODEL_MISMATCH` | 3 | 未报告模型身份/报告了别的模型 |
| `PROVIDER_UNREACHABLE` | 3 | 连接失败（ECONNREFUSED 等） |
| `PROVIDER_UNAVAILABLE` | 3 | 5xx/过载 |
| `AUTH_REJECTED` | 3 | 401/403 |
| `MODEL_UNAVAILABLE` | 3 | 模型不存在或无权限 |
| `RATE_LIMITED` | 3 | 429 |
| `INVALID_REQUEST` | 3 | 400 |
| `BUDGET_EXCEEDED` | 3 | 原生预算耗尽 |
| `TIMEOUT` | 3 | 超过 `--timeout` |
| `ENGINE_PROTOCOL_ERROR` / `UNKNOWN_FAILURE` | 3 | 无结果事件/未分类失败 |
| `IO_ERROR` | 1 | 意外文件系统错误 |
| `INTERRUPTED` | 130 | 用户中断 |

退出码：`0` 成功，`2` 配置/用法，`3` 引擎/供应商，`1` 其它内部错误。

## 4. Python API（进程内集成）

```python
import os
from selfhost.models.service import ModelService
from selfhost.models.native_claude import EngineError
from selfhost.models.model_config import ConfigError

service = ModelService(
    config_dir=os.environ["CINDY_MODEL_CONFIG_DIR"],  # 或显式私有路径
    environ=os.environ,                                 # 凭证环境只在这里读取
)

profiles = service.list()                   # 可安全返回给前端
selection = service.resolve("deepseek-preview", model=None)  # 仍无密钥
payload = service.start(
    "deepseek-preview",
    prompt,
    state_dir="/data3/.../tasks/123/model",
    workspace="/data3/.../project",
    tools=("Read", "Write"),
)
session_id = payload["result"]["sessionId"]

payload2 = service.resume(
    "deepseek-preview",
    session_id,
    prompt2,
    state_dir="/data3/.../tasks/123/model",
    workspace="/data3/.../project",
    tools=("Read", "Write"),
)
```

`service.start/resume` 返回的字典就是上面的 CLI 成功 JSON。`ConfigError.code` 和 `EngineError.code` 提供上表错误码；`EngineError.status/retryable/detail` 同样已脱敏。

## 5. 会话与状态

- `start` 生成/接受 UUID 并传给原生 CLI 的 `--session-id`；`resume` 使用 `--resume`。
- 状态目录固定为一个供应商路由：`route.json` 只保存 `providerId`、`model` 和 `baseUrlSha256`（无端点明文、无凭证）。更换 profile 模型后复用旧目录会得到 `STATE_ROUTE_MISMATCH`。
- 原生 transcript 位于 `<stateDir>/claude/projects/.../<sessionId>.jsonl`；`resume` 成功后会返回 `transcriptSha256`。同一任务请复用同一 `stateDir`。
- 每个进程的环境从空开始：固定 `PATH`，新建 `HOME`/`CLAUDE_CONFIG_DIR`/缓存/TMP，`--setting-sources ""`、空 MCP、禁用 hooks、禁用 slash commands。小模型/别名环境变量全部钉到选定模型，阻止默认/回退模型。
- 工具必须显式授权；不使用 `--dangerously-skip-permissions`。写工具由原生权限模式 `dontAsk` + `--allowedTools` 控制，拒绝会得到 `TOOL_DENIED`。
- 状态目录、配置目录和报告均为 `0700/0600`；prompt 走 stdin，不出现在进程参数。

## 6. Agent/任务界面接入建议

1. UI 只列 `service.list().profiles`，让用户选 `id` 和 `allowedModels` 中的模型。
2. UI 创建任务时只提交 `profileId/model/prompt/workspace/tools`，`stateDir` 由任务服务在 data3 上分配（`0700`）。
3. 任务服务调用 `service.start`，持久化 `result.sessionId`、`stateDir` 和 `selection`。
4. 续聊/追问调用 `service.resume`，必须带同一 `stateDir` 和会话编号；不要换 profile 或模型。
5. 把 `error.code` 映射成 UI 文案；`retryable` 决定是否提供重试。不要解析原始 stderr。
6. 任务结束后按自己的保留策略清理 `stateDir`；本接口不自动删除。

## 7. 复跑验证

```sh
# 无网络的 profile/引擎/服务/CLI 单元测试
CINDY_MODEL_PREVIEW_TMP=<data3-tmp> python selfhost/tests/model_preview_engine.py -v

# 真实授权网关：list/show/resolve + 一次 Write + 同会话续聊 + 配置拒绝/脱敏
CINDY_MODEL_PREVIEW_MODEL='tencent-cloud/deepseek-v4.1-flash-1017[1m]' \
CINDY_MODEL_PREVIEW_TMP=<data3-tmp> \
CINDY_MODEL_PREVIEW_EVIDENCE=selfhost/tests/model_preview_interface_20261202.json \
python selfhost/tests/model_preview_interface.py -v
```

## 8. 当前边界

- 只实现 `claude-code` 引擎；Codex/Pi 不在本接口的启动路径内。
- 不提供 UI 组件、模型路由/余额/账号池/本地模型发现；这些仍属于 M02–M04 的后续工作。
- 模型身份来自原生 CLI 的 `modelUsage` 自报，不是供应商侧证明。
- 本接口只保证 Linux 原生 ELF Claude Code；Windows/完整安装包需另验。
