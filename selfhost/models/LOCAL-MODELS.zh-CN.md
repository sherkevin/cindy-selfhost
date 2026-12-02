# 本地模型发现、选择与健康（M04）

本模块只实现**显式配置的本机运行时**发现/选择/探针契约，供 GUI 或运行器读取。它不扫描局域网、不枚举端口、不读取真实私有 profile 或凭证、不访问第三方端点、不下载模型，也不把云端目录或当前 API 模型当成已安装本地模型。

## 1. 与上游规则的关系

固定 v0.1.150 的[本地模型筛选规则](https://github.com/makecindy/cindy/blob/v0.1.150/docs/product-rules/local-model-selection.md)描述的是**下载推荐目录**（能力/速度/实际内存、featuredIds、包装证据）。本模块不复刻推荐名单，也不把候选自动晋升为推荐；它只处理用户已经显式配置的**本机服务**里实际列出的模型：

- 模型来自本机 `GET /v1/models` 响应，而不是云端 catalog；
- 不做自动选择，不按名称猜型号，不跨 endpoint 或跨模型回退；
- 空清单是服务端的权威结果，不用旧目录/云端目录复活；
- 发现失败保留上一份成功快照并标 `stale`；非法快照不替换好快照；
- 手动选择/删除不触发下载、不改变已安装模型。

复用上游语义：

- `packages/model-providers/src/modelDiscovery.ts` 的 `parseModelsListResponse`：接受 `{data:[...]}`、`{models:[...]}`、字符串数组；id 可来自 `id`/`slug`/`key`/`model_name`/`model_id`；名称来自 `display_name`/`name`；上下文读取 `context_length`/`context_window`/`max_context_length`/`max_input_tokens`/`limit.context`（十进制字符串也接受）。
- `packages/model-providers/src/providerDetection.ts` 与 `lmstudio`/`llamacpp`/`vllm`/`litellm` preset：本机运行时是 loopback 服务，不按显示名判定品牌或身份。
- M08 `model_metadata.sanitize_metadata`：名称、上下文、最大输出经同一套安全字段校验；本地模型的 `price = null`/`priceSource = "unknown"`，不继承云端价格；`status` 为 `unknown`，不伪造 active。
- 本机服务不读取凭证；配置里也不接受 `apiKey`/`token`/`authorization` 等字段。

## 2. 显式配置

```json
{
  "schemaVersion": 1,
  "endpoints": [
    {
      "id": "ollama-local",
      "name": "Ollama (loopback)",
      "baseUrl": "http://127.0.0.1:11434",
      "modelsPath": "/v1/models",
      "chatPath": "/v1/chat/completions",
      "timeoutMs": 2000,
      "staleAfterSeconds": 60
    }
  ]
}
```

- `endpoints` 1–8 项，id 唯一，字段仅限模板中的键；未知/凭证字段直接拒绝（错误不含值）。
- `baseUrl` 必须是 **loopback origin**（`localhost`、`127.0.0.0/8`、`::1`），**必须显式带端口**，不能带 userinfo/query/fragment/path。不提供默认端口、局域网或公网地址。
- `modelsPath`/`chatPath` 必须是安全的绝对 ASCII 路径；默认 `/v1/models`、`/v1/chat/completions`。
- `timeoutMs` 50–10000；`staleAfterSeconds` 1–3600。
- 配置文件由调用方显式传入；不会读取 `~/.config/cindy/models` 或任何真实私有 profile。模板见 `local-endpoints.example.json`。

## 3. 发现、快照与 stale

发现就是对本机 endpoint 发一个 `GET modelsPath`。不跟踪重定向（3xx 视为 HTTP 错误），不读取响应正文用于错误消息。

快照状态：

| state | 含义 |
| --- | --- |
| `fresh` | 最近一次成功发现，且在 `staleAfterSeconds` 内 |
| `stale` | 有过成功快照，但已超过 TTL，或最近一次刷新失败；保留旧模型 |
| `unavailable` | 从未成功，且最近一次失败 |
| `unknown` | 尚未执行发现 |

- 成功空数组是权威结果：`models = []`、state `fresh`，选择时得到 `LOCAL_MODEL_NOT_FOUND`，不回填旧模型。
- 失败（不可达、超时、HTTP 错误、非法 JSON/形状）在存在旧成功快照时保留旧模型并标 `stale`，同时记录安全错误分类；没有旧快照时 state `unavailable`、`models = []`。
- 快照写入使用**同目录 0600 临时文件**：写入后 flush/fsync，再 `os.replace` 原子替换；中断/替换失败时旧文件保持完整，临时文件清理。写入后尽量 fsync 目录。
- 部分刷新（CLI 只指定一个 `--endpoint`）会把刷新结果与现有合法快照合并，保留其他仍配置的 endpoint；同一快照用相邻 `.lock` 文件串行刷新。仅传 `--snapshot-out` 也会读取其中上次成功的清单。Linux 使用 `flock`，Windows 使用字节范围锁（真机待验）。共享文件在持锁时读取和替换，避免后写者静默丢失先写者的 endpoint。
- 快照兼容性沿用现有 endpoint 路由字段作为指纹：`baseUrl`（包含端口）、`modelsPath`、`chatPath` 任一变化即隔离该条旧快照；`timeoutMs`/`staleAfterSeconds` 改变不丢弃已存模型。缺少 `endpoint` 块的旧格式快照仍兼容。被移除配置的 endpoint 条目不会进入输出。
- 快照可通过 `snapshot-out` 持久化（Linux 权限 `0600`，Windows 使用当前账号的专用目录）并由 `snapshot-in` 恢复；恢复时重新校验 endpoint id/baseUrl/modelsPath/chatPath，错误分类和 warnings 重新按 allowlist 投影，不复制任意诊断文本。

快照 JSON 关键字段：

```json
{
  "schemaVersion": 1,
  "endpointId": "ollama-local",
  "endpoint": { "id": "ollama-local", "baseUrl": "http://127.0.0.1:11434", "modelsPath": "/v1/models", "chatPath": "/v1/chat/completions", "staleAfterSeconds": 60 },
  "state": "fresh",
  "checkedAt": "2026-12-02T00:00:00Z",
  "lastSuccessAt": "2026-12-02T00:00:00Z",
  "error": null,
  "warnings": [],
  "health": { "state": "available", "category": "available", "description": "The local endpoint listed its models." },
  "models": [
    {
      "identity": "local:qwen2.5:7b",
      "providerId": "local",
      "modelId": "qwen2.5:7b",
      "name": "Qwen 2.5 7B",
      "contextWindow": 32768,
      "contextWindowSource": "local-endpoint",
      "maxOutputTokens": null,
      "maxOutputTokensSource": "unknown",
      "price": null,
      "priceSource": "unknown",
      "status": "unknown"
    }
  ]
}
```

安全错误分类（只输出 category/description/status，绝不含响应正文、URL query 或供应商诊断）：

`endpoint_unreachable`、`timeout`、`http_error`、`malformed_response`、`response_too_large`、`auth_rejected`、`model_not_found`、`invalid_request`、`rate_limited`、`provider_unavailable`、`config_invalid`、`selection_invalid`、`discovery_unavailable`。

## 4. 精确选择与重选

- 选择必须给出完整、精确的 `modelId`；不按大小写、前后缀、显示名、alias 或“第一个模型”匹配。
- 只允许使用当前 endpoint 快照中的模型；不跨 endpoint 回退，不访问云端 provider，不自动换模型。
- 找不到时返回 `LOCAL_MODEL_NOT_FOUND`（category `model_not_found`），并在错误中附带最多 50 个 `availableModels`，供 GUI 重选。
- 没做发现时返回 `LOCAL_DISCOVERY_REQUIRED`；发现从未成功时返回 `LOCAL_DISCOVERY_UNAVAILABLE`。
- 快照 `stale` 时仍可精确选择已知模型，但结果带 `"stale": true` 与 snapshot error；不把 stale 当 fresh，也不因 stale 自动改选。
- 选择结果包含只读的 `invocation` 路由（`protocol: "openai-chat"`, `baseUrl`, `chatPath`, exact `modelId`, `authentication: "none"`），供 GUI/运行器决定是否调用；本模块不把本地模型伪装成云端 provider。
- 选择结果的 `health` 默认是 `unknown`/`unobserved`：列表成功不等于模型推理成功。

## 5. 可选模型探针（mock 与真实区分）

`probe` 是显式调用，不在发现/选择时自动执行。它向本机 endpoint 发一次最小 OpenAI chat-completions 请求：

```json
{ "model": "<exact modelId>", "messages": [{"role":"user","content":"Reply with exactly LOCAL_OK"}], "max_tokens": 8, "temperature": 0, "stream": false }
```

- 成功要求回复 **trim 后精确等于** `LOCAL_OK`；解释性回复（例如 `LOCAL_OK because ...`）不算成功。
- OpenAI 兼容响应可能省略顶层 `model`；省略时接受。**若出现 `model`**，它必须是字符串且与配置的精确 `modelId` 完全一致；错误或非字符串模型返回 `model_mismatch`，不得因文本碰巧正确而成功。
- 成功只输出固定健康分类 `probe_available`、`matchedExpectedText: true`、HTTP 状态、耗时和模型 id；**不复制模型输出文本**。
- 失败按 allowlist 分类：`unexpected_response`、`model_mismatch`、`empty_response`、`malformed_response`、`timeout`、`endpoint_unreachable`、`model_not_found`、`auth_rejected`、`provider_unavailable` 等；响应正文不进入错误。
- 本机未安装任何本地运行时，本包测试中的 probe 全部是 **loopback synthetic mock**；没有实际本地模型推理证据。真实运行时需要操作员显式配置 endpoint 并自行执行 `local probe`。

## 6. CLI / 服务契约

```sh
# 发现配置中的所有 loopback endpoint；可读入/写出快照
python selfhost/models/model_cli.py local discover \
  --config /data3/.../local-endpoints.json \
  --snapshot-out /data3/.../local-snapshot.json

# 精确选择；无 snapshot-in 时自动发现一次；有 snapshot-in 时离线选择
python selfhost/models/model_cli.py local select \
  --config /data3/.../local-endpoints.json \
  --endpoint ollama-local --model 'qwen2.5:7b' \
  --snapshot-in /data3/.../local-snapshot.json

# 显式探针（测试用 mock；真实运行时由操作员决定）
python selfhost/models/model_cli.py local probe \
  --config /data3/.../local-endpoints.json \
  --endpoint ollama-local --model 'qwen2.5:7b' \
  --snapshot-in /data3/.../local-snapshot.json
```

- 退出码：`0` 成功；`2` 配置/快照/选择错误（含 `LOCAL_MODEL_NOT_FOUND`）；`3` 发现不可用或探针失败。
- 错误 JSON 固定为 `{"schemaVersion","interfaceVersion","ok":false,"error":{code,message,category,description,status,retryable,detail,availableModels?}}`。
- `discover` 的单个 endpoint 失败不会让命令失败：失败进入快照 state/error，仍返回 0；配置本身非法才返回 2。
- Python API：`LocalModelService(endpoints, fetcher=None, snapshots=None)`，方法 `discover(endpoint_id=None)`、`select(endpoint_id, model_id, snapshot=None)`、`probe(...)`，以及 `snapshot_payload()`/`snapshots_from_document()`；输出均为 JSON-safe、无凭证。

## 7. 测试

```sh
CINDY_MODEL_PREVIEW_TMP=<data3-tmp> python selfhost/tests/model_preview_local_models.py -v
```

覆盖：loopback 显式配置与拒绝 LAN/公网/路径/凭证字段，三种模型列表形状，id 别名键，精确选择/无回退，available/empty/malformed/unreachable/timeout/HTTP 错误，TTL stale 与失败后 stale 保留，快照往返和 endpoint 绑定，快照原子写中断保留旧文件、临时文件清理，部分刷新保留另一 endpoint，并发刷新持锁不丢失，endpoint 配置变化隔离旧模型，探针成功/解释性回复/错误模型/非字符串模型/空响应/非法 JSON/HTTP 错误/超时，CLI discover/select/probe 与脱敏。全部使用本机合成 loopback 服务，不访问真实本地或第三方模型。

## 8. 边界

- 不实现下载、安装、卸载、内存/平台推荐或 `featuredIds`；这些属于上游本地目录/下载 UI。
- 不实现 GUI/renderer 或 `chat/server.py`；只提供只读契约。
- 不做 LAN/端口扫描、不探测未配置的主机。
- 不读取或保存凭证；不支持需要 API key 的本地服务（可另加显式凭证契约，但当前无）。
- `invocation` 是 OpenAI chat-completions 契约；现有原生 Claude Code 引擎只适用于 Anthropic Messages 兼容的本机服务，本包没有真实运行时可用于该路径，因此未把本地模型伪装成 Claude 配置。
- 当前机器没有 `ollama`、`llama-server`、LM Studio 或 vLLM 可执行文件；没有执行真实本地模型推理。
