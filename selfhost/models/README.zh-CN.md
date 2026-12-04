# 模型配置与原生引擎（P09 / M01–M04）

本目录把"用自己的 API Key 配置一个模型，并让原生 Claude Code 真正跑起来"做成可复用的自托管模块。它不新建模型面板，也不复制一份模型注册表：

- 供应商地址和模型编号来自原版 `packages/model-providers/catalog/providers.json` 的预设（例如 `deepseek` → `deepseek-flash`，Claude Code 端点为 `https://api.deepseek.com/anthropic`）。
- 凭证和端点使用 Claude Code 自己的环境契约：`ANTHROPIC_BASE_URL`、`ANTHROPIC_AUTH_TOKEN`/`ANTHROPIC_API_KEY`、模型编号，以及原版 `env-builder.ts` 同样使用的 `CLAUDE_CODE_MAX_CONTEXT_TOKENS`。
- 调用使用 Claude Code 官方无头接口 `claude -p --output-format stream-json`，续聊使用 `--resume <session-id>`。没有另造协议或包装器。

## 文件

| 文件 | 用途 |
| --- | --- |
| `model_config.py` | 配置/私有 profile 读取、隔离环境、模型身份比对、错误分类、凭证脱敏。 |
| `native_claude.py` | 可复用的原生 Claude Code 启动器：`start` / `resume`、显式错误、路由钉住、stdin prompt。 |
| `service.py` | 面向预览 Agent/任务界面的稳定 `ModelService` API（`list/show/resolve/start/resume/launch/restart`）。 |
| `launch_state.py` | 操作员 `launch.json` 记录：profile/精确模型/session id，`0600`、无凭证/端点。 |
| `model_cli.py` | 同一接口的稳定 JSON CLI；新增 `catalog` 选择器元数据/健康投影，不接收命令行密钥或 prompt 明文。 |
| `model_metadata.py` | M08 元数据优先级与健康投影：固定目录、观察/force/用户覆盖、上下文/价格来源、同名身份、停用/未知状态。 |
| `local_models.py` | M04 显式 loopback 本地模型发现/精确选择/快照 stale/探针契约；无扫描、无凭证。 |
| `METADATA.zh-CN.md` | M08 数据契约、优先级、用户覆盖子集、健康/停用/价格来源与 CLI 用法。 |
| [模型组操作手册](MODEL-GROUPS.zh-CN.md) | 升级旧状态、维护两组来源和额度、确认切换，以及重启后重放事件。 |
| `LOCAL-MODELS.zh-CN.md` | M04 本地 endpoint 配置、快照状态、精确选择、探针与 CLI 契约。 |
| `local-endpoints.example.json` | 显式 loopback 本地 endpoint 配置示例；无凭证。 |
| `metadata-overrides.example.json` | 用户元数据覆盖示例；无凭证。 |
| `health-observations.example.json` | 健康观测输入示例（available/unavailable）。 |
| `disabled-models.example.json` | 独立停用轴示例。 |
| `prices.example.json` | 独立用户参考价覆盖示例。 |
| `usage_ledger.py` | S08 收据级模型用量/成本账本：真实回执字段、幂等导入、按账号/伙伴/项目/任务/模型/引擎/币种查询、价格快照。 |
| `usage_ledger_cli.py` | S08 稳定 JSON CLI（`import/list/summary/show/prices`）；无网络、无模型调用。 |
| `USAGE-LEDGER.zh-CN.md` | 回执格式、价格/币种/缺失值语义、持久化/去重/重启、复用与边界。 |
| `usage-receipt.example.json` | 合成 S08 回执示例（无凭证/消息/私有路径）。 |
| `billing_ledger.py` | M07 本地模拟积分/礼品卡账本：余额、幂等兑换、用量扣减和明细；无支付/网络。 |
| `billing_ledger_cli.py` | M07 稳定 JSON CLI（`seed/preview/redeem/balance/usage/entries/charge`）。 |
| `BILLING.zh-CN.md` | 礼品卡去向、兑换幂等、余额/用量口径、面板与边界。 |
| `gift-cards.example.json` | 合成礼品卡示例（赠送与购买各一张，无真实支付）。 |
| `provider_sharing.py` | M05/N09 共享供应商授权、成员 token/成本预算、撤销/到期、无密钥模型选择 route 和本地账本。 |
| `provider_sharing_cli.py` | 共享供应商/成员预算稳定 JSON CLI（`share-set/member-set/select/record/status/usage/revoke/run`）。 |
| `provider_sharing_runner.py` | 最小 owner-local Runner 适配器：验证 ticket、调用私有 profile 原生引擎、回执入账；不返回凭据。 |
| `provider_sharing_chat.py` | 正常 Chat 登录 bridge：验证 Chat access token、从 `/api/me` 取成员身份并签发模型 principal；不接受自报 account。 |
| `provider_sharing_remote.py` | M05 transport-free 远端执行帧契约：校验 ticket task/model，复用原子 claim/runner/ledger；不含网络传输。 |
| `PROVIDER-SHARING.zh-CN.md` | 共享授权、预算口径、回执幂等、安全边界与上游复用/未验项。 |
| `MODEL-CLOSURE-20261203.zh-CN.md` | M01/M02/M03/M04/M05/M08/S08 的完整通过/仍缺边界、真实/合成分类和证据索引。 |
| `auxiliary_models.py` | M08 显式辅助模型链的 schema/effort 校验、同名规格/上下文投影、失败回退、最低强度适配和显式 one-shot 执行；无默认模型、无凭证输出。 |
| `AUXILIARY-MODELS.zh-CN.md` | 辅助链入口、schema/effort、失败回退、最低强度适配、真实 one-shot 和 Web 页边界。 |
| `model-health.html` / `model-health-page.mjs` | M08 原 Web 可见的模型信息/路由/健康页；独立模块，不改 task-ui 媒体/历史逻辑。 |
| `provider-sharing.example.json` | 合成共享供应商配置（只含 credentialEnv 名字）。 |
| `verify_model.py` | 操作员可直接运行的深度验证工具。默认做健康检查、真实工具动作、同会话续聊、本地错误路径和引擎检查。 |
| `config.example.json` | 原生 Claude Code settings 模板；凭证只写 `${DEEPSEEK_API_KEY}` 引用，不含任何真实密钥。 |
| `profile.example.json` | 私有 profile 模板（接口 v1）；默认模型与 `allowedModels` 精确固定到已授权 DeepSeek 模型。 |
| `INTERFACE.zh-CN.md` | 稳定私有接口契约：配置、CLI、Python API、错误码、会话/状态和安全边界。 |
| `../tests/model_preview_config.py` | 无网络的聚焦单元测试（34 项）。 |
| `../tests/model_preview_engine.py` | 无网络的 profile/引擎/服务/CLI 测试（25 项）。 |
| `../tests/model_preview_operator.py` | 无网络的 operator launch/restart、严格 pin、隔离和 artifact 测试（18 项）。 |
| `../tests/model_preview_metadata.py` | 无网络的 M08 优先级/身份/价格/健康/停用/CLI 测试（38 项）。 |
| `../tests/model_preview_auxiliary.py` | M08 辅助链 schema/effort/同名规格/失败回退/最低强度/CLI 测试（10 项）。 |
| `../tests/m01_product_e2e.mjs` | M01 原版 Web 正常产品链：Claude Code/DeepSeek 目录、真实 artifact.md 工具、runner 重启同会话续跑；截图和回执。 |
| `../tests/usage_price_browser.mjs` | 真实 Chromium 正常 preview 入口：固定用量多实例/多引擎逐轮回执、币种汇总、价格快照、重复导入不重记。 |
| `../tests/test_billing_ledger.py` | M07 离线积分/礼品卡账本测试：幂等兑换、跨账号拒绝、过期、余额/用量、无网络路径（10 项）。 |
| `../tests/billing_browser.mjs` | 真实 Chromium 正常 preview 入口：从主页面进入 `/billing`，重复兑换只记一次、余额与明细、非回环/支付请求为零。 |
| `../tests/provider_settings_browser.mjs` | 真实 Chromium 正常 preview 入口：保存/重开自有 API、两条已批准模型切换、真实请求模型核对、失败提示和密钥不落盘。 |
| `../tests/model_health_browser.mjs` | 真实 Chromium 经正常 `preview-release init/start` 打开原 Web `/models`，验证同名规格、价格单位/币种/来源、上下文、健康、授权、显式链失败回退、最低强度和默认无配置引导。 |
| `../tests/model_preview_release_model_ui.py` | `runner/model-settings.json` 投影默认 `/models`、无配置引导及不落真实 token 的测试（2 项）。 |
| `../tests/model_preview_release_model_ui.py` | 既有 `runner/model-settings.json` 投影默认模型页、无配置引导和不在 profile 落真实 token 的测试（2 项）。 |
| `../tests/model_preview_local_models.py` | loopback 合成服务的 M04 发现/选择/快照/探针测试（38 项）。 |
| `../tests/model_preview_usage_ledger.py` | S08 回执导入/查询/重复/价格变化/脱敏测试（20 项）。 |
| `../tests/model_preview_provider_sharing.py` | M05/N09 授权、预算、撤销/到期、跨账号、并发、回执、本地 Runner 和远端帧契约测试（36 项）。 |
| `../tests/model_preview_provider_sharing_chat.py` | Chat 登录 bridge、成员身份提取、loopback/token 权限和不可伪造 account 测试（6 项）。 |
| `../tests/model_preview_live.py` | `verify_model.py` 的一次完整真实模型集成测试；无配置时自动跳过。 |
| `../tests/model_preview_interface.py` | start/resume、配置拒绝和脱敏的真实集成测试。 |
| `../tests/model_preview_operator_live.py` | launch + 新进程 restart、缺失环境、隔离和脱敏的真实集成测试。 |
| `../tests/model_preview_live_20261202.json` | `verify_model.py` 本次 Linux 实跑的脱敏回执。 |
| `../tests/model_preview_interface_20261202.json` | 接口 v1 本次 Linux 实跑的脱敏回执。 |
| `../tests/model_preview_operator_20261202.json` | operator launch/restart 本次 Linux 实跑的脱敏回执。 |

## 快速开始

所有临时文件、缓存和报告都放在 data3 的工作目录；不要把密钥写进仓库。

### 1. 已授权的环境变量（本机实测路径）

```sh
export ANTHROPIC_BASE_URL='https://<已授权端点>/...'
export ANTHROPIC_AUTH_TOKEN='...'          # 或 ANTHROPIC_API_KEY
export CINDY_MODEL_PREVIEW_TMP=/data3/.../tmp

python selfhost/models/verify_model.py \
  --from-env \
  --model 'tencent-cloud/deepseek-v4.1-flash-1017[1m]' \
  --report /data3/.../model-preview.json
```

工具只读取 `ANTHROPIC_BASE_URL` 和两个凭证变量之一；`CLAUDECODE`、`CLAUDE_CONFIG_DIR`、代理变量和调用方其他环境都不会传进子进程。

### 2. 私有 settings 文件（推荐给操作员）

把 `config.example.json` 复制到仓库外（例如 `~/.config/cindy/models/deepseek.json`），保持 `chmod 600`，然后：

```sh
export DEEPSEEK_API_KEY='...'
python selfhost/models/verify_model.py \
  --settings ~/.config/cindy/models/deepseek.json \
  --report /data3/.../model-preview.json
```

settings 文件是原生 Claude Code 形状：`model` 加 `env`。本模块额外支持 `"${DEEPSEEK_API_KEY}"` 引用，让版本库里的模板永远不含密钥；也支持 `providerId`/`providerName` 两个可选元数据。文件里有字面密钥时，工具会拒绝权限宽于 `0600` 的文件。工具只读取 `model`/`env`，**不会**把该文件交给 CLI，因此原文件里的 hooks、permissions、plugins 不会执行。

### 3. 原版预设目录

```sh
export DEEPSEEK_API_KEY='...'
python selfhost/models/verify_model.py \
  --preset deepseek --preset-model deepseek-flash \
  --report /data3/.../model-preview.json
```

预设的模型列表、上下文窗口和 Claude Code 端点直接读原版目录；默认凭证变量是 `<PRESET>_API_KEY`，可用 `--token-env` 改名。本次环境没有 `DEEPSEEK_API_KEY`，所以这条路径只做了目录/配置单元测试，未向 DeepSeek 发真实请求。

## 预览 Agent/任务界面接口

界面只传 profile 编号、可选模型、prompt、状态目录、workspace 和工具授权；密钥与端点始终留在后端私有 profile/环境里。完整契约见 [INTERFACE.zh-CN.md](INTERFACE.zh-CN.md)。

```sh
export CINDY_MODEL_CONFIG_DIR=/data3/.../cindy-models   # 0700
mkdir -p "$CINDY_MODEL_CONFIG_DIR" && chmod 700 "$CINDY_MODEL_CONFIG_DIR"
# 复制 profile.example.json 为 $CINDY_MODEL_CONFIG_DIR/deepseek-preview.json，
# 填入私有网关卡地址，保持 chmod 600，并保证 ANTHROPIC_AUTH_TOKEN 已在服务环境。

python selfhost/models/model_cli.py list --config-dir "$CINDY_MODEL_CONFIG_DIR"
python selfhost/models/model_cli.py resolve --profile deepseek-preview --config-dir "$CINDY_MODEL_CONFIG_DIR"
python selfhost/models/model_cli.py start --profile deepseek-preview \
  --state-dir /data3/.../tasks/1/model --prompt-file /data3/.../task.prompt \
  --tools Write --config-dir "$CINDY_MODEL_CONFIG_DIR"
# 续聊：同一个 state-dir + 上一步返回的 sessionId
python selfhost/models/model_cli.py resume --profile deepseek-preview \
  --session-id <uuid> --state-dir /data3/.../tasks/1/model --prompt-file - \
  --config-dir "$CINDY_MODEL_CONFIG_DIR"

# 操作员启动/进程重启：不需要记住 sessionId
python selfhost/models/model_cli.py launch --profile deepseek-preview \
  --state-dir /data3/.../tasks/2/model --prompt-file /data3/.../task.prompt \
  --tools Write --config-dir "$CINDY_MODEL_CONFIG_DIR"
python selfhost/models/model_cli.py restart --profile deepseek-preview \
  --state-dir /data3/.../tasks/2/model --prompt-file /data3/.../resume.prompt \
  --config-dir "$CINDY_MODEL_CONFIG_DIR"
```

profile 只接受 `${ENV_NAME}` 凭证引用，`modelMatch: "exact"` 时 `allowedModels` 只能包含那一个精确模型。`launch` 把 profile/模型/session 写入 `launch.json`（`0600`，无凭证/端点）；`restart` 校验 profile、模型、路由后原会话续聊。进程内可以直接用 `ModelService`，返回结构、错误码和退出码与 CLI 相同。

## 模型选择器元数据与健康（M08）

```sh
# 固定上游目录（provider-models.json / providers.json）
python selfhost/models/model_cli.py catalog --provider deepseek

# 显式合成覆盖/健康/停用/参考价；不会读取私有 profile 或凭证环境
python selfhost/models/model_cli.py catalog \
  --overrides /data3/.../metadata-overrides.json \
  --health /data3/.../health.json \
  --disabled /data3/.../disabled.json \
  --prices /data3/.../prices.json
```

优先级从低到高：preset 回退 → 固定 provider 目录 → 供应商观察 → 带 reason 的强制修正 → 用户 `baseModels` → 用户 provider patch → `perAgent`。每行输出 context/maxOutput/status/price 等字段的来源；缺字段为 `null`/`unknown`。健康状态只接受调用方观测（`available`/`unavailable`/`unknown`）；没有观测就是 `unknown`，不伪造时间或成功。停用是独立轴，不覆盖已观测健康值。同名供应商/模型按 `providerId:modelId` 分开，不按显示名合并。详见 [METADATA.zh-CN.md](METADATA.zh-CN.md)。

## 任务用量与成本账本（S08）

原生 `model_cli` 结果或执行端回执可通过同一产品 CLI 落到本地 SQLite 账本，按账号、伙伴、项目、任务、模型、引擎和原始币种核对：

```sh
python selfhost/models/usage_ledger_cli.py import   --ledger /data3/.../usage-ledger.sqlite   --receipt /data3/.../usage-receipt.json --price /data3/.../prices.json
python selfhost/models/usage_ledger_cli.py list --ledger /data3/.../usage-ledger.sqlite   --account acct-a --task task-1 --model deepseek-flash
python selfhost/models/usage_ledger_cli.py summary --ledger /data3/.../usage-ledger.sqlite
python selfhost/models/usage_ledger_cli.py prices --ledger /data3/.../usage-ledger.sqlite
```

缺失价格、缺失 token、订阅/赠送和不同币种分别显示，未知值不写 0；同一回执 ID/轮次重复导入只记一次。格式、幂等、价格快照、许可与边界见 [USAGE-LEDGER.zh-CN.md](USAGE-LEDGER.zh-CN.md)。

## 共享供应商与成员预算（M05/N09）

显式分享 provider/模型给成员，成员只得到无密钥 route；成员预算在本地 SQLite 回执中原子扣减，撤销/到期/失败都有明确结果。操作入口和边界见 [PROVIDER-SHARING.zh-CN.md](PROVIDER-SHARING.zh-CN.md)。

## 本地模型发现与选择（M04）

只针对显式配置的 loopback 本机服务，不扫描局域网或端口、不读取凭证、不访问第三方端点：

```sh
python selfhost/models/model_cli.py local discover \
  --config /data3/.../local-endpoints.json --snapshot-out /data3/.../local-snapshot.json
python selfhost/models/model_cli.py local select \
  --config /data3/.../local-endpoints.json --endpoint ollama-local \
  --model 'qwen2.5:7b' --snapshot-in /data3/.../local-snapshot.json
python selfhost/models/model_cli.py local probe \
  --config /data3/.../local-endpoints.json --endpoint ollama-local \
  --model 'qwen2.5:7b' --snapshot-in /data3/.../local-snapshot.json
```

模型列表接受 `{data:[...]}` / `{models:[...]}` / 字符串数组；选择必须精确匹配 `modelId`，找不到时返回带 `availableModels` 的重选错误，不跨 endpoint/模型或云端回退。发现失败保留旧成功快照并标 `stale`；成功空列表是权威空清单。探针只在显式调用时发一次最小 chat-completions 请求；本机无真实本地运行时，测试全部是 loopback mock。详见 [LOCAL-MODELS.zh-CN.md](LOCAL-MODELS.zh-CN.md)。

## 默认验证内容

| 检查 | 做法 | 通过条件 |
| --- | --- | --- |
| `health` | `claude -p`，关闭工具，固定答复 | 返回 `MODEL_HEALTHY`，`modelUsage` 与配置模型一致 |
| `toolAction` | 只开放 `Write`，要求写 `note.txt` | 真实 `tool_use`、文件内容等于随机串、无权限拒绝、模型一致 |
| `resume` | `--resume <session-id>`，关闭工具 | 返回同一会话编号并复述随机串 |
| `transcript` | 读取隔离 `CLAUDE_CONFIG_DIR` 下的 JSONL | 会话文件存在、含随机串和 `Write` 工具记录，输出 SHA-256 |
| `providerError:unreachableEndpoints` | 关闭的回环端口，`CLAUDE_CODE_MAX_RETRIES=0` | 分类 `unavailable`，不误报成功 |
| `providerError:providerUnavailable` | 本地回环 503 | 分类 `provider_unavailable`，HTTP 503 |
| `providerError:credentialRejected` | 本地回环 401 | 分类 `auth`，HTTP 401 |
| `providerError:modelUnavailable` | 本地回环 404 | 分类 `model_unavailable`，并保留原生 `--model` 重选提示 |
| `engineInspection` | 只读探测 claude/codex/pi 与上游适配器 | 不调用模型 |
| `credentialLeakage` | 对全部原始输出和报告扫描凭证的各种编码 | 出现次数必须为 0 |

错误探针全部在本机回环完成，不消耗真实供应商额度；它们使用固定的假凭证，真实凭证不会传给这些子进程。`CLAUDE_CODE_MAX_RETRIES=0` 是原生 CLI 的环境开关，避免 401/5xx 重试拖住验证。

退出码：`0` 通过，`1` 验证失败，`2` 配置错误。

## 安全边界

- 子进程从空环境开始，固定 `PATH`；每次运行新建 `HOME`、`CLAUDE_CONFIG_DIR`、缓存、临时目录和 workspace，权限均为 `0700`。
- 不传 `--dangerously-skip-permissions`；工具动作只用 `--tools Write --allowedTools Write --permission-mode dontAsk`，且检查写入目标必须是本次临时 workspace 内的 `note.txt`。
- `--setting-sources ""`、`--strict-mcp-config --mcp-config '{"mcpServers":{}}'`、`--settings '{"disableAllHooks":true}'`、`--disable-slash-commands`：不加载用户/项目设置、hooks、插件或 MCP。
- `ANTHROPIC_SMALL_FAST_MODEL`、`ANTHROPIC_DEFAULT_{HAIKU,SONNET,OPUS}_MODEL` 全部钉到所选模型，禁止隐式落到 Anthropic 默认模型或付费回退模型。
- 报告里不出现凭证、原始输出或端点主机名；端点只保留 `kind` 和 `originSha256`。报告文件以 `0600` 写入。
- 每条 CLI 输出在进入报告前先做凭证/端点脱敏；最后再对全部原始字节做一次独立泄漏扫描。

## 本次实测（2026-12-02，Linux）

- 原生 Claude Code `2.1.312`，模型 `tencent-cloud/deepseek-v4.1-flash-1017[1m]`，真实 BYOK 环境。
- 健康调用返回 `MODEL_HEALTHY`；`modelUsage` 精确报告同一模型。
- 真实 `Write` 工具调用一次，`note.txt` 内容与随机串一致；随后 `--resume` 使用同一会话编号复核随机串。
- 原生会话 JSONL：`fca40dc4697e36e5502ac6841514156396fbc3135fade0ead336fe865dc55eb6`（单次运行；证据文件里另有一次运行的值）。
- 四个本地错误路径均得到预期分类；凭证泄漏扫描 0 次。详见 `../tests/model_preview_live_20261202.json`。
- **接口 v1**：`model_cli.py list/show/resolve`、真实 `Write` 工具动作、同一 `stateDir`/会话编号 `--resume` 均通过；`MODEL_NOT_ALLOWED`、`PROFILE_INSECURE`、`CREDENTIAL_MISSING` 三个配置拒绝路径和本地 401 的 `AUTH_REJECTED` 脱敏路径全部通过。回执不含凭证或端点主机。详见 `../tests/model_preview_interface_20261202.json`。
- **操作员 launch/restart**：环境引用-only profile、严格精确模型、`launch.json`（`0600`）、一次真实 `Write`、独立新进程 `restart` 同会话复述随机串、缺失环境时不生成任何状态、另一 profile 复用状态被 `LAUNCH_PROFILE_MISMATCH` 拒绝、字面凭证 profile 被 `PROFILE_INSECURE` 拒绝。状态目录/transcript 扫描未出现凭证或端点。详见 `../tests/model_preview_operator_20261202.json`。
- **M08 元数据/健康**：38 个确定性测试通过；固定目录中 `deepseek:deepseek-flash` 投影为 context `1000000`、maxOutput `384000`、参考价 `input 0.3 / output 1.2`，来源均为 `upstream-provider-catalog`；缺字段/目录不可用/健康缺失均为 `null`/`unknown`；同名供应商两行互不合并；无效/凭证样式 override 被隔离且不进入输出。健康原因只输出 allowlist `category` + 固定 `description`，任意供应商诊断文本（含数组/对象槽位）只产生短警告且不复制原文。无网络、无真实账号、无计费。
- **M04 本地模型**：37 个确定性测试通过；仅显式 loopback 合成 endpoint；发现/精确选择/空清单/非法响应/不可达/超时/HTTP 错误/TTL stale/失败后 stale/快照往返/探针 mock 全部通过，供应商诊断与响应正文未进入输出。探针要求 trim 后精确 `LOCAL_OK`，响应声明 `model` 时必须与配置 ID 完全一致（省略则按协议接受）。快照原子写/中断保留旧文件；单 endpoint 刷新保留其他 endpoint；并发刷新持锁合并；endpoint 配置变化隔离旧条目。本机没有 Ollama/LM Studio/llama.cpp/vLLM，未执行真实本地模型推理；probe 成功仅证明 mock 契约。无端口扫描、无凭证、无下载。
- 原生 Codex `codex-cli 0.171.0` 用仓库原有 `../tests/harness/codex_loopback.py` 和本地确定性 Responses 模拟模型跑通两组会话的创建与续聊（4 次请求、无工具调用、无付费模型）。PATH 上的 `codex` 是共享账号包装器，不是原生 ELF；本次显式使用 `codex-cockpit` 的原生 ELF 并隔离 `CODEX_HOME`。
- Pi：本机没有 `pi` 可执行文件，也没有已配置的 Pi 模型；按"不下载大型依赖栈"的要求只做适配器静态检查，未运行模型。

## 与上游源码的对应

| 能力 | 上游依据 |
| --- | --- |
| Claude Code 环境/凭证/端点 | `packages/maker-core/src/agents/claude-code/env-builder.ts`（`ANTHROPIC_BASE_URL`、鉴权环境、`CLAUDE_CODE_MAX_CONTEXT_TOKENS`、敏感变量剥离） |
| Claude Code 会话/续聊 | `packages/maker-core/src/agents/claude-code/index.ts`（SDK/原生 CLI、`resume`） |
| 供应商/模型选择 | `packages/model-providers/catalog/providers.json`、`provider-models.json`；`src/types.ts` 的 provider/runtime/model 形状 |
| Codex 配置与续聊 | `packages/maker-core/src/agents/codex/index.ts`（`codex app-server`、`thread/start`、`thread/resume`、`CODEX_HOME`） |
| Pi 配置与续聊 | `packages/maker-core/src/agents/pi/index.ts`（`pi --mode rpc`、隔离 configHome 中的 `models.json`、API key 环境插值、`switch_session`） |

## 范围与未验项

- M01：Claude Code 的真实工具调用、续聊、模型身份已完成；Codex 仅完成本地模拟模型的创建/续聊，Pi 未运行。
- M02：支持按模型编号切换和上游预设选型；**没有**实现多来源路由、余额耗尽切换、思考强度联动和计费核对。
- M03：支持 BYOK/API Key 的隔离配置与验证；**没有**实现订阅账号池、登录验证、单独禁用和配额读取。
- M04：新增显式 loopback 本地模型发现/精确选择/stale 快照/可选探针契约；`invocation` 为 OpenAI chat-completions，未接入原生 Claude 引擎（仅 Anthropic Messages 兼容本地服务才适用，本机无运行时）；**没有**实现 GUI 选择器、下载/安装/推荐、LAN 扫描或真实本地模型推理。
- M08：元数据优先级/来源、同名身份、context/参考价、停用/健康/未知投影已覆盖；显式辅助模型链的失败回退、最低强度适配、真实 one-shot、模型 CLI 和原 Web `/models` 页已实际通过；Desktop 提示/冷却 UI、目录成员增删、真实 billing/账号 UI 仍未实现。
- 操作员 `launch`/`restart` 已在 Linux 上用独立 CLI 进程验证；systemd/容器级守护、跨机器迁移和 Windows 未验。
- 未验证 Windows/Android/完整安装包、真实 DeepSeek 官方端点（本机无 `DEEPSEEK_API_KEY`）以及 Codex/Pi 的真实付费/订阅模型。模型身份是 CLI 的 `modelUsage` 自报，不是供应商侧证明。
