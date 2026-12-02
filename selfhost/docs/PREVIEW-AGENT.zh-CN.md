# 伙伴与真实任务执行闭环（预览）

这个切片把已有的伙伴登记、项目管理、任务队列、执行凭据、模板主机、项目文件 MCP 工具和原生 Claude Code 串成一条可复核的本地闭环。操作员用一个命令就能建立隔离项目、登记伙伴、派发一项小型工程任务、看到真实文件写入、运行固定验收、在同一原生会话里继续第二项任务，并确认两个项目/角色的原生会话互不混用。

## 复用的部分

不重写执行器，只补集成入口：

| 环节 | 复用的现有组件 |
| --- | --- |
| 身份、伙伴与项目 | `selfhost/chat/store.py`、`supervisor.py`、`runner_api.py` |
| 角色模板与执行机 | `selfhost/chat/recruitment.py`、`selfhost/runner/template_host.py` |
| 原生模型会话 | `selfhost/runner/text_runner.py`、`model_adapters.py`、`text_only_proxy.py` |
| 文件工具与固定检查 | `selfhost/runner/project_tools.py`、`selfhost/chat/delivery.py` |
| 群外管理 | 现有 `/selfhost/v1/projects/...` 房间、派单与审核路由 |

`selfhost/runner/preview_agent.py` 是新增的本地操作员入口。它只负责私有目录、项目/伙伴/房间/凭据和主机配置的准备，实际领取、续租、工具调用、会话续聊和结算仍由原运行器完成。群聊文本不能选择可执行文件、模型、授权目录以外的文件或命令。

## 操作员入口

模型设置沿用管理员已有的本机网关。入口从 `ANTHROPIC_BASE_URL` 与 `ANTHROPIC_AUTH_TOKEN`（或 `ANTHROPIC_API_KEY`）生成仅当前账号可读的临时设置文件，不打印凭据；也可以 `--settings` 指向已有的授权设置文件。

```sh
python selfhost/runner/preview_agent.py \
  --dir /absolute/private/test-parent \
  --binary /absolute/path/to/native/claude \
  --codex /absolute/path/to/native/codex \
  --model 'tencent-cloud/deepseek-v4.1-flash-1017[1m]' \
  --output /absolute/private/test-parent/receipt.json
```

入口在临时私有目录中建立 SQLite、隔离交付目录和回环 HTTP 服务。一个确定性的本机 Codex 负责人只负责请求已批准的角色；真正的 Claude Code 伙伴随后读取、写入 `index.html`、`theme.css`、`status.json`、`notes.md`，并调用 `check_delivery` 直到全部通过。结束后保留的只有操作员显式指定的回执文件。

## 真实验收

`selfhost/tests/harness/preview_agent_e2e.py` 在同一个数据库和回环服务上运行两个项目：

- 项目 A 的「Preview board」房间：负责人招募实施工程师，工程师完成第一项任务；随后群外主管直接派第二项任务给同一伙伴，必须续用同一原生会话。
- 项目 A 的「Preview isolation」房间：同一伙伴在另一房间建立独立原生会话，交付 `room2.md`。
- 项目 B 的「Release notes」房间：另一伙伴交付 `changelog.md` 与 `release.json`。

```sh
python selfhost/tests/harness/preview_agent_e2e.py \
  --dir /absolute/private/test-parent \
  --claude /absolute/path/to/native/claude \
  --codex /absolute/path/to/native/codex \
  --model 'tencent-cloud/deepseek-v4.1-flash-1017[1m]' \
  --output /absolute/private/acceptance
```

本次 Linux 实测（2026-12-02）使用真实 `tencent-cloud/deepseek-v4.1-flash-1017[1m]` 网关和原生 Claude Code 2.1.312，47.5 秒完成 7 个任务、11 条群消息：

| 复核项 | 实际值 |
| --- | --- |
| 结果 | `PASS` |
| 项目/房间 | 2 个项目、3 个房间 |
| 任务与消息 | 7 个任务全部完成、11 条消息 |
| 同房间续聊 | 两轮实施任务共用一个原生会话 `d8c44192-520a-431a-90a3-a1e81a1f14d7` |
| 角色会话隔离 | 3 个实施会话与 3 个负责人会话各不相同 |
| 固定检查 | 首次、第二房间、发布房间与最终检查均通过 |
| 文件版本 | `notes.md` 与 `status.json` 均从版本 1 升到 2，`index.html` 未被第二轮改动 |
| 群外审核 | `accepted` |

完整会话编号、任务编号、文件 SHA-256 与逐轮回执见[验收回执](../tests/harness/preview_agent-receipt.json)。

不调用模型的快速契约检查覆盖确定性负责人、快照校验、项目/房间/交付准备和私有设置文件权限：

```sh
python -m unittest selfhost.tests.harness.preview_agent_contract -v
```

## 观察到的边界

- 仅回环 HTTP，不开放公网端口、TLS 或图形界面；没有调用官方 Cindy 服务。
- 负责人使用本机确定性 Codex 回环模型，只负责招募；真正写入文件的是原生 Claude Code。真实 Codex 供应商、桌面账号和两小时持续执行仍需各自验收。
- 交付层只接受 `txt`、`md`、`html`、`css`、`json` 文本文件，单文件不超过 32 KiB；不读取任意源码库、不执行构建或项目自定义测试、不下载依赖。
- `selfhost/supervisor-mcp` 的 Node stdio 适配器未在本机运行：其 `npm` 依赖未安装且不能离线取得。本次验收直接使用它所封装的同一条 supervisor HTTP 路由（建群、派单、审核），因此该适配器本身仍是一个明确的集成点。
- 真实模型验收为显式启用的独立脚本，不计入默认单元测试；默认测试只覆盖不调用模型的契约。

## 上游关系

Cindy 桌面端把项目工作目录、伙伴会话编号和回复文件交给原有适配器；本切片沿用这些接入点，把跨主机角色的文件授权、版本和固定检查放在自建服务端校验。[Claude Code 适配器](https://github.com/makecindy/cindy/blob/49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815/packages/maker-core/src/agents/claude-code/index.ts) · [Codex 适配器](https://github.com/makecindy/cindy/blob/49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815/packages/maker-core/src/agents/codex/index.ts) · [群聊客户端](https://github.com/makecindy/cindy/blob/49da5e4cefdedc7b486e1371c8e8bc5e5dcf2815/apps/desktop/src/main/maker-ipc/chatServer.ts)
